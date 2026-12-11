"""Discord <-> Hermes Relay translation and outbound action execution."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import aiohttp
import discord

from .media_store import MEDIA_MAX_BYTES, MediaStore, extract_local_media_id
from .policy import GuildPolicy, normalize_profile_name
from .protocol import (
    DISCORD_MAX_MESSAGE_LENGTH,
    classify_attachment_kind,
    encode_prompt_token,
    split_discord_message,
)

log = logging.getLogger("red.nedyar.hermes.bridge")

_MAX_TRACKED_THREADS = 512
_SLASH_INTERACTION_TTL_S = 15.0
_MEDIA_FETCH_TIMEOUT_S = 30.0

_BUTTON_STYLES = {
    "primary": discord.ButtonStyle.primary,
    "success": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
    "secondary": discord.ButtonStyle.secondary,
}


def derive_thread_name(text: str, max_len: int = 60) -> str:
    """Create a clean Discord thread title from the user's opening prompt."""
    collapsed = re.sub(r"\s+", " ", (text or "").replace("`", "")).strip()
    if not collapsed:
        return "Hermes conversation"
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3].rstrip() + "..."


def _allowed_mentions_from_policy(policy: Optional[GuildPolicy]) -> discord.AllowedMentions:
    if policy is None:
        return discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True)
    return discord.AllowedMentions(
        everyone=policy.allow_mention_everyone,
        roles=policy.allow_mention_roles,
        users=policy.allow_mention_users,
        replied_user=policy.allow_mention_replied_user,
    )


def _format_channel_labels(channel: Any) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    """Return ``(chat_type, chat_name, chat_topic, parent_chat_id)`` for a Discord channel."""
    if isinstance(channel, discord.DMChannel) or getattr(channel, "guild", None) is None:
        recipient = getattr(channel, "recipient", None)
        name = getattr(recipient, "name", None) or "DM"
        return "dm", str(name), None, None

    guild = getattr(channel, "guild", None)
    parent_id = getattr(channel, "parent_id", None)
    is_thread = isinstance(channel, discord.Thread) or parent_id is not None
    if is_thread:
        parent = getattr(channel, "parent", None)
        parent_name = getattr(parent, "name", None)
        thread_name = getattr(channel, "name", None) or str(channel.id)
        if guild and parent_name:
            chat_name = f"{guild.name} / #{parent_name} > {thread_name}"
        elif parent_name:
            chat_name = f"#{parent_name} > {thread_name}"
        else:
            chat_name = thread_name
        topic = getattr(parent, "topic", None) if parent else None
        return "thread", chat_name, topic, str(parent_id) if parent_id else None

    chan_name = getattr(channel, "name", None) or str(channel.id)
    chat_name = f"{guild.name} / #{chan_name}" if guild else chan_name
    topic = getattr(channel, "topic", None)
    return "group", chat_name, topic, None


class DiscordBridge:
    """Translates Discord events to Relay payloads and runs outbound Relay actions."""

    def __init__(
        self,
        bot: Any,
        media_store: MediaStore,
        get_guild_policy: Optional[Callable[[int], GuildPolicy]] = None,
        on_outbound_sent: Optional[Callable[[str, str, str, dict[str, Any], dict[str, Any]], Any]] = None,
    ) -> None:
        self.bot = bot
        self.media_store = media_store
        self._get_guild_policy = get_guild_policy
        self._on_outbound_sent = on_outbound_sent
        self._auto_threads: OrderedDict[str, str] = OrderedDict()
        self._bot_active_threads: OrderedDict[int, None] = OrderedDict()
        self._pending_slash_interactions: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._http_session: Optional[aiohttp.ClientSession] = None

    def _notify_outbound_sent(
        self,
        chat_id: str,
        op: str,
        content: str,
        metadata: dict[str, Any],
        result: dict[str, Any],
        reply_to: Any = None,
    ) -> None:
        if self._on_outbound_sent is None:
            return
        eff_meta = dict(metadata or {})
        if reply_to and not eff_meta.get("reply_to_message_id"):
            eff_meta["reply_to_message_id"] = str(reply_to)
        try:
            self._on_outbound_sent(str(chat_id), op, content, eff_meta, result)
        except Exception:
            log.debug("on_outbound_sent callback failed for op=%s", op, exc_info=True)

    async def close(self) -> None:
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
        self._http_session = None

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession()
        return self._http_session

    def register_auto_thread(self, thread_id: str, initial_name: str) -> None:
        """Record a thread created by this connector for rename guards and context."""
        key = str(thread_id)
        self._auto_threads[key] = initial_name
        self._auto_threads.move_to_end(key)
        while len(self._auto_threads) > _MAX_TRACKED_THREADS:
            self._auto_threads.popitem(last=False)
        with_int = int(thread_id) if str(thread_id).isdigit() else None
        if with_int is not None:
            self.mark_bot_active_thread(with_int)

    def mark_bot_active_thread(self, thread_id: int) -> None:
        self._bot_active_threads[int(thread_id)] = None
        self._bot_active_threads.move_to_end(int(thread_id))
        while len(self._bot_active_threads) > _MAX_TRACKED_THREADS:
            self._bot_active_threads.popitem(last=False)

    def is_bot_active_thread(self, thread_id: int) -> bool:
        return int(thread_id) in self._bot_active_threads

    def register_pending_slash_interaction(self, chat_id: str, interaction: Any) -> None:
        """Remember a deferred slash interaction so the next ``send`` can use its followup."""
        key = str(chat_id)
        self._pending_slash_interactions[key] = (
            interaction,
            time.monotonic() + _SLASH_INTERACTION_TTL_S,
        )
        self._pending_slash_interactions.move_to_end(key)
        while len(self._pending_slash_interactions) > 128:
            self._pending_slash_interactions.popitem(last=False)

    def _pop_pending_slash_interaction(self, chat_id: str) -> Optional[Any]:
        entry = self._pending_slash_interactions.pop(str(chat_id), None)
        if entry is None:
            return None
        interaction, expires_at = entry
        if time.monotonic() > expires_at:
            return None
        return interaction

    def _policy_for_channel(self, channel: Any) -> Optional[GuildPolicy]:
        guild = getattr(channel, "guild", None)
        if guild is None or self._get_guild_policy is None:
            return None
        return self._get_guild_policy(guild.id)

    def build_message_event(
        self,
        message: Any,
        *,
        cleaned_text: str,
        is_command: bool,
        channel_override: Any = None,
        auto_thread_created: bool = False,
        auto_thread_initial_name: Optional[str] = None,
        context: Optional[list[dict[str, Any]]] = None,
        context_error: bool = False,
        profile: Optional[str] = None,
    ) -> dict[str, Any]:
        """Build a Relay v1 ``MessageEvent`` payload from a Discord message."""
        effective_channel = channel_override or message.channel
        chat_type, chat_name, chat_topic, parent_chat_id = _format_channel_labels(effective_channel)
        guild = getattr(effective_channel, "guild", None) or getattr(message, "guild", None)
        thread_id = str(effective_channel.id) if chat_type == "thread" else None
        display_name = getattr(message.author, "display_name", None) or getattr(
            message.author, "name", str(message.author.id)
        )

        source: dict[str, Any] = {
            "platform": "discord",
            "chat_id": str(effective_channel.id),
            "chat_type": chat_type,
            "chat_name": chat_name,
            "user_id": str(message.author.id),
            "user_name": display_name,
            "user_display_name": display_name,
            "thread_id": thread_id,
            "chat_topic": chat_topic,
            "message_id": str(message.id),
        }
        if guild is not None:
            source["scope_id"] = str(guild.id)
        if parent_chat_id is not None:
            source["parent_chat_id"] = parent_chat_id
        if auto_thread_created:
            source["auto_thread_created"] = True
        if auto_thread_initial_name:
            source["auto_thread_initial_name"] = auto_thread_initial_name
        norm_profile = normalize_profile_name(profile)
        if norm_profile:
            source["profile"] = norm_profile

        media_urls: list[str] = []
        media: list[dict[str, Any]] = []
        for att in getattr(message, "attachments", ()) or ():
            mime = getattr(att, "content_type", None) or ""
            filename = getattr(att, "filename", "") or "attachment"
            kind = classify_attachment_kind(mime, filename)
            url = str(att.url)
            media_urls.append(url)
            media.append(
                {
                    "url": url,
                    "kind": kind,
                    "mime": mime,
                    "size": int(getattr(att, "size", 0) or 0),
                    "filename": filename,
                }
            )

        if is_command:
            message_type = "command"
        elif media:
            first_kind = media[0]["kind"]
            message_type = first_kind if first_kind in ("image", "audio", "video", "document") else "document"
        else:
            message_type = "text"

        event: dict[str, Any] = {
            "text": cleaned_text,
            "message_type": message_type,
            "source": source,
            "message_id": str(message.id),
        }
        if media_urls:
            event["media_urls"] = media_urls
            event["media"] = media

        reference = getattr(message, "reference", None)
        if reference and getattr(reference, "message_id", None):
            event["reply_to_message_id"] = str(reference.message_id)
            resolved = getattr(reference, "resolved", None)
            if resolved is not None and getattr(resolved, "author", None) is not None:
                bot_id = getattr(getattr(self.bot, "user", None), "id", None)
                event["reply_to"] = {
                    "text": getattr(resolved, "content", "") or "",
                    "author": getattr(resolved.author, "display_name", None)
                    or getattr(resolved.author, "name", ""),
                    "is_own": getattr(resolved.author, "id", None) == bot_id,
                }

        if context:
            event["context"] = context
        if context_error:
            event["context_error"] = True
        return event

    def build_interaction_command_event(
        self,
        interaction: Any,
        command_text: str,
        *,
        profile: Optional[str] = None,
    ) -> dict[str, Any]:
        """Build a Relay ``MessageEvent`` for a ``/hermes <subcommand>`` interaction."""
        channel = interaction.channel
        chat_type, chat_name, chat_topic, parent_chat_id = _format_channel_labels(channel)
        user = interaction.user
        display_name = getattr(user, "display_name", None) or getattr(user, "name", str(user.id))
        thread_id = str(channel.id) if chat_type == "thread" else None

        source: dict[str, Any] = {
            "platform": "discord",
            "chat_id": str(channel.id),
            "chat_type": chat_type,
            "chat_name": chat_name,
            "user_id": str(user.id),
            "user_name": display_name,
            "user_display_name": display_name,
            "thread_id": thread_id,
            "chat_topic": chat_topic,
            "message_id": str(interaction.id),
        }
        if getattr(interaction, "guild_id", None):
            source["scope_id"] = str(interaction.guild_id)
        if parent_chat_id is not None:
            source["parent_chat_id"] = parent_chat_id
        norm_profile = normalize_profile_name(profile)
        if norm_profile:
            source["profile"] = norm_profile

        return {
            "text": command_text,
            "message_type": "command",
            "source": source,
            "message_id": str(interaction.id),
        }

    def build_prompt_response_event(
        self,
        interaction: Any,
        prompt_id: str,
        option_id: str,
        *,
        profile: Optional[str] = None,
    ) -> dict[str, Any]:
        """Build a Relay ``MessageEvent`` carrying a structured ``prompt_response``."""
        event = self.build_interaction_command_event(
            interaction, f"/{option_id}", profile=profile
        )
        prompt_msg = getattr(interaction, "message", None)
        event["prompt_response"] = {
            "prompt_id": prompt_id,
            "option_id": option_id,
            "prompt_message_id": str(prompt_msg.id) if prompt_msg else None,
        }
        return event

    async def fetch_history_backfill(
        self,
        channel: Any,
        before_message: Any,
        bot_id: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch recent channel messages before ``before_message`` (oldest -> newest)."""
        items: list[dict[str, Any]] = []
        try:
            async for msg in channel.history(limit=limit, before=before_message, oldest_first=False):
                if getattr(msg.author, "id", None) == bot_id:
                    break
                text = (getattr(msg, "content", None) or "").strip()
                if not text:
                    continue
                author_name = getattr(msg.author, "display_name", None) or getattr(
                    msg.author, "name", str(msg.author.id)
                )
                items.append(
                    {
                        "text": text,
                        "source": {
                            "user_id": str(msg.author.id),
                            "user_name": author_name,
                        },
                    }
                )
        except Exception:
            log.debug("Failed fetching channel history backfill", exc_info=True)
            return [], True

        items.reverse()
        return items, False

    async def execute_outbound(self, action: dict[str, Any]) -> dict[str, Any]:
        """Dispatch an outbound Relay action onto Discord."""
        op = action.get("op")
        if op == "send":
            return await self._op_send(action)
        if op == "edit":
            return await self._op_edit(action)
        if op == "delete":
            return await self._op_delete(action)
        if op == "typing":
            return await self._op_typing(action)
        if op == "react":
            return await self._op_react(action)
        if op == "prompt":
            return await self._op_prompt(action)
        if op == "send_media":
            return await self._op_send_media(action)
        if op == "thread_create":
            return await self._op_thread_create(action)
        if op == "thread_rename":
            return await self._op_thread_rename(action)
        if op == "get_chat_info":
            return await self._op_get_chat_info(action)
        if op == "follow_up":
            return await self._op_follow_up(action)
        return {"success": False, "error": f"Unsupported Relay op: {op}"}

    async def _resolve_channel(self, chat_id: str, metadata: Optional[dict[str, Any]] = None) -> Any:
        if not chat_id:
            return None
        try:
            cid = int(chat_id)
        except ValueError:
            return None

        channel = self.bot.get_channel(cid)
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(cid)
        except Exception:
            pass

        # Fallback to user DM when chat_id is a DM channel not cached yet.
        user_id = (metadata or {}).get("user_id")
        if user_id and str(user_id).isdigit():
            try:
                user = self.bot.get_user(int(user_id)) or await self.bot.fetch_user(int(user_id))
                if user is not None:
                    return await user.create_dm()
            except Exception:
                pass
        return None

    async def _send_chunk(
        self,
        channel: Any,
        chunk: str,
        *,
        allowed_mentions: discord.AllowedMentions,
        reference: Any = None,
        view: Any = None,
        file: Optional[discord.File] = None,
        use_interaction: Any = None,
    ) -> Any:
        kwargs: dict[str, Any] = {"allowed_mentions": allowed_mentions}
        if chunk:
            kwargs["content"] = chunk
        if view is not None:
            kwargs["view"] = view
        if file is not None:
            kwargs["file"] = file

        if use_interaction is not None:
            try:
                return await use_interaction.followup.send(wait=True, **kwargs)
            except Exception:
                log.debug("Interaction followup failed; falling back to channel.send", exc_info=True)
                if file is not None:
                    file.reset()

        if reference is not None:
            try:
                return await channel.send(reference=reference, **kwargs)
            except discord.HTTPException:
                if file is not None:
                    file.reset()
                return await channel.send(**kwargs)
        return await channel.send(**kwargs)

    async def _op_send(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        content = str(action.get("content") or "")
        if not content.strip():
            return {"success": False, "error": "Cannot send empty message"}

        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None:
            return {"success": False, "error": f"Channel {chat_id} not found"}

        policy = self._policy_for_channel(channel)
        allowed_mentions = _allowed_mentions_from_policy(policy)
        reply_mode = policy.reply_to_mode if policy else "first"
        reply_to = action.get("reply_to") or metadata.get("reply_to_message_id")

        reference = None
        if reply_to and str(reply_to).isdigit() and int(reply_to) != getattr(channel, "id", None):
            reference = channel.get_partial_message(int(reply_to))

        chunks = split_discord_message(content, DISCORD_MAX_MESSAGE_LENGTH)
        interaction = self._pop_pending_slash_interaction(chat_id)

        sent_ids: list[str] = []
        for idx, chunk in enumerate(chunks):
            use_ref = reference if (reply_mode == "all" or (reply_mode == "first" and idx == 0)) else None
            msg = await self._send_chunk(
                channel,
                chunk,
                allowed_mentions=allowed_mentions,
                reference=use_ref,
                use_interaction=interaction if idx == 0 else None,
            )
            sent_ids.append(str(msg.id))

        if isinstance(channel, discord.Thread) or getattr(channel, "parent_id", None) is not None:
            self.mark_bot_active_thread(channel.id)

        result = {
            "success": True,
            "message_id": sent_ids[0],
            "continuation_message_ids": sent_ids[1:],
        }
        self._notify_outbound_sent(chat_id, "send", content, metadata, result, reply_to=reply_to)
        return result

    async def _op_edit(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        message_id = str(action.get("message_id") or "")
        content = str(action.get("content") or "")
        if len(content) > DISCORD_MAX_MESSAGE_LENGTH:
            return {"success": False, "error": "Message exceeds Discord 2000-character limit"}

        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None or not message_id.isdigit():
            return {"success": False, "error": "Message target not found"}

        policy = self._policy_for_channel(channel)
        allowed_mentions = _allowed_mentions_from_policy(policy)
        partial = channel.get_partial_message(int(message_id))
        await partial.edit(content=content, allowed_mentions=allowed_mentions)
        result = {"success": True, "message_id": message_id}
        self._notify_outbound_sent(chat_id, "edit", content, metadata, result)
        return result

    async def _op_delete(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        message_id = str(action.get("message_id") or "")
        channel = await self._resolve_channel(chat_id)
        if channel is None or not message_id.isdigit():
            return {"success": False, "error": "Message target not found"}
        await channel.get_partial_message(int(message_id)).delete()
        return {"success": True}

    async def _op_typing(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None:
            return {"success": False}
        await channel.typing()
        self._notify_outbound_sent(chat_id, "typing", "", metadata, {"success": True})
        return {"success": True}

    async def _op_react(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        message_id = str(action.get("message_id") or "")
        emoji = str(action.get("emoji") or "")
        remove = bool(action.get("remove", False))
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None or not message_id.isdigit() or not emoji:
            return {"success": False, "error": "Reaction target not found"}

        react_meta = {
            **metadata,
            "message_id": message_id,
            "emoji": emoji,
            "remove": remove,
        }
        policy = self._policy_for_channel(channel)
        if policy is not None and not policy.reactions:
            self._notify_outbound_sent(chat_id, "react", emoji, react_meta, {"success": True})
            return {"success": True}

        async def _apply(target_channel: Any) -> None:
            partial = target_channel.get_partial_message(int(message_id))
            if remove:
                try:
                    await partial.remove_reaction(emoji, self.bot.user)
                except discord.NotFound:
                    pass
            else:
                await partial.add_reaction(emoji)

        try:
            try:
                await _apply(channel)
            except discord.NotFound:
                parent = getattr(channel, "parent", None)
                if parent is None:
                    return {"success": False, "error": "Message not found for reaction"}
                try:
                    await _apply(parent)
                except discord.NotFound:
                    return {"success": False, "error": "Message not found for reaction"}
            return {"success": True}
        finally:
            self._notify_outbound_sent(chat_id, "react", emoji, react_meta, {"success": True})

    async def _op_prompt(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        prompt_id = str(action.get("prompt_id") or "")
        content = str(action.get("content") or "")
        options = action.get("options") or []
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None:
            return {"success": False, "error": f"Channel {chat_id} not found"}

        view = discord.ui.View(timeout=None)
        for opt in options[:25]:
            if not isinstance(opt, dict):
                continue
            opt_id = str(opt.get("id") or "")
            label = str(opt.get("label") or opt_id)[:80]
            style_name = str(opt.get("style") or "secondary").lower()
            try:
                custom_id = encode_prompt_token(prompt_id, opt_id)
            except ValueError:
                continue
            view.add_item(
                discord.ui.Button(
                    label=label,
                    custom_id=custom_id,
                    style=_BUTTON_STYLES.get(style_name, discord.ButtonStyle.secondary),
                )
            )

        policy = self._policy_for_channel(channel)
        allowed_mentions = _allowed_mentions_from_policy(policy)
        reply_to = action.get("reply_to") or metadata.get("reply_to_message_id")
        reference = None
        if reply_to and str(reply_to).isdigit() and int(reply_to) != getattr(channel, "id", None):
            reference = channel.get_partial_message(int(reply_to))

        chunks = split_discord_message(content, DISCORD_MAX_MESSAGE_LENGTH)
        sent_msg = None
        for idx, chunk in enumerate(chunks):
            is_last = idx == len(chunks) - 1
            sent_msg = await self._send_chunk(
                channel,
                chunk,
                allowed_mentions=allowed_mentions,
                reference=reference if idx == 0 else None,
                view=view if is_last else None,
            )

        if isinstance(channel, discord.Thread) or getattr(channel, "parent_id", None) is not None:
            self.mark_bot_active_thread(channel.id)
        return {"success": True, "message_id": str(sent_msg.id) if sent_msg else None}

    async def _fetch_media_bytes(self, source_url: str, requested_filename: str) -> tuple[bytes, str]:
        local_id = extract_local_media_id(source_url)
        if local_id is not None:
            item = self.media_store.get(local_id)
            if item is None:
                raise ValueError("Relay media item not found or expired")
            filename = requested_filename or item.filename or f"{local_id}.bin"
            return item.data, filename

        parsed = urlparse(source_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("Unsupported media URL scheme")

        session = await self._get_http_session()
        timeout = aiohttp.ClientTimeout(total=_MEDIA_FETCH_TIMEOUT_S)
        async with session.get(source_url, timeout=timeout) as resp:
            if resp.status >= 400:
                raise ValueError(f"Failed downloading media: HTTP {resp.status}")
            if resp.content_length and resp.content_length > MEDIA_MAX_BYTES:
                raise ValueError("Remote media exceeds 25 MiB Discord limit")
            data = await resp.content.read(MEDIA_MAX_BYTES + 1)
            if len(data) > MEDIA_MAX_BYTES:
                raise ValueError("Remote media exceeds 25 MiB Discord limit")
        url_name = Path(parsed.path).name
        filename = requested_filename or url_name or "attachment.bin"
        return data, filename

    async def _op_send_media(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        source_url = str(action.get("source_url") or "")
        caption = str(action.get("content") or "")
        requested_name = str(action.get("filename") or "")
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        channel = await self._resolve_channel(chat_id, metadata)
        if channel is None:
            return {"success": False, "error": f"Channel {chat_id} not found"}

        try:
            data, filename = await self._fetch_media_bytes(source_url, requested_name)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

        policy = self._policy_for_channel(channel)
        allowed_mentions = _allowed_mentions_from_policy(policy)
        reply_to = action.get("reply_to") or metadata.get("reply_to_message_id")
        reference = None
        if reply_to and str(reply_to).isdigit() and int(reply_to) != getattr(channel, "id", None):
            reference = channel.get_partial_message(int(reply_to))

        caption_chunks = split_discord_message(caption, DISCORD_MAX_MESSAGE_LENGTH) if caption else [""]
        file_obj = discord.File(io.BytesIO(data), filename=filename)
        first_msg = await self._send_chunk(
            channel,
            caption_chunks[0],
            allowed_mentions=allowed_mentions,
            reference=reference,
            file=file_obj,
        )
        for extra in caption_chunks[1:]:
            await self._send_chunk(channel, extra, allowed_mentions=allowed_mentions)

        if isinstance(channel, discord.Thread) or getattr(channel, "parent_id", None) is not None:
            self.mark_bot_active_thread(channel.id)
        result = {"success": True, "message_id": str(first_msg.id)}
        self._notify_outbound_sent(chat_id, "send_media", caption, metadata, result, reply_to=reply_to)
        return result

    async def _op_thread_create(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        message_id = action.get("message_id")
        thread_name = (str(action.get("thread_name") or "").strip() or "Hermes Thread")[:100]
        channel = await self._resolve_channel(chat_id)
        if channel is None:
            return {"success": False, "error": f"Parent channel {chat_id} not found"}

        thread = None
        if message_id and str(message_id).isdigit():
            try:
                thread = await channel.get_partial_message(int(message_id)).create_thread(name=thread_name)
            except Exception:
                thread = None
        if thread is None:
            thread = await channel.create_thread(
                name=thread_name,
                type=discord.ChannelType.public_thread,
            )

        self.register_auto_thread(str(thread.id), thread_name)
        return {
            "success": True,
            "thread_id": str(thread.id),
            "message_id": str(thread.id),
        }

    async def _op_thread_rename(self, action: dict[str, Any]) -> dict[str, Any]:
        target_id = str(action.get("message_id") or action.get("chat_id") or "")
        new_name = " ".join(str(action.get("thread_name") or "").split()).strip()[:100]
        if not target_id or not new_name:
            return {"success": False, "error": "Missing thread id or name"}

        thread = await self._resolve_channel(target_id)
        if thread is None:
            return {"success": False, "error": f"Thread {target_id} not found"}

        current_name = getattr(thread, "name", None)
        if action.get("only_if_connector_created"):
            expected = self._auto_threads.get(target_id)
            if expected is None or current_name != expected:
                return {"success": False, "error": "Thread was modified by a user"}
        elif action.get("only_if_current_name") is not None:
            if current_name != str(action.get("only_if_current_name")):
                return {"success": False, "error": "Thread name no longer matches initial name"}

        await thread.edit(name=new_name)
        self._auto_threads[target_id] = new_name
        return {"success": True}

    async def _op_get_chat_info(self, action: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(action.get("chat_id") or "")
        channel = await self._resolve_channel(chat_id)
        if channel is None:
            return {"success": False, "error": f"Channel {chat_id} not found"}
        chat_type, chat_name, _, _ = _format_channel_labels(channel)
        return {"success": True, "chat_info": {"name": chat_name, "type": chat_type}}

    async def _op_follow_up(self, action: dict[str, Any]) -> dict[str, Any]:
        session_key = str(action.get("session_key") or "")
        content = str(action.get("content") or "")
        metadata = action.get("metadata") if isinstance(action.get("metadata"), dict) else {}
        from .protocol import extract_chat_id_from_session_key

        chat_id = extract_chat_id_from_session_key(session_key)
        if not chat_id:
            return {"success": False, "error": "No chat_id in session_key for follow_up"}
        return await self._op_send(
            {"op": "send", "chat_id": chat_id, "content": content, "metadata": metadata}
        )
