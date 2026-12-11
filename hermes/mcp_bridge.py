"""Redbot Discord inspection, command-tree discovery, and cog execution bridge for MCP."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

import discord
from discord.ext import commands
from discord.ext.commands.view import StringView

try:
    from redbot.core.commands import Context as _BaseContext
except ImportError:  # pragma: no cover
    _BaseContext = commands.Context

from .mcp_policy import (
    MCPPolicy,
    evaluate_mcp_command,
    is_mcp_actor_allowed,
    resolve_effective_mcp_policy,
    scrub_obj,
    scrub_secrets,
)

log = logging.getLogger("red.nedyar.hermes.mcp")

_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
_SNOWFLAKE_SEQ = itertools.count(int(time.time() * 1000) << 22)


def _next_synthetic_id() -> int:
    return next(_SNOWFLAKE_SEQ)


def serialize_embed(embed: Any) -> dict[str, Any]:
    """Serialize a ``discord.Embed`` into a compact JSON-friendly dict."""
    if embed is None:
        return {}
    out: dict[str, Any] = {}
    if getattr(embed, "title", None):
        out["title"] = str(embed.title)
    if getattr(embed, "description", None):
        out["description"] = str(embed.description)
    if getattr(embed, "url", None):
        out["url"] = str(embed.url)
    author = getattr(embed, "author", None)
    if author and getattr(author, "name", None):
        out["author"] = str(author.name)
    footer = getattr(embed, "footer", None)
    if footer and getattr(footer, "text", None):
        out["footer"] = str(footer.text)
    fields = getattr(embed, "fields", None) or ()
    if fields:
        out["fields"] = [
            {
                "name": str(getattr(f, "name", "")),
                "value": str(getattr(f, "value", "")),
                "inline": bool(getattr(f, "inline", False)),
            }
            for f in fields
        ]
    ts = getattr(embed, "timestamp", None)
    if ts is not None and hasattr(ts, "isoformat"):
        out["timestamp"] = ts.isoformat()
    return out


def _lookup_command(mapping: dict[str, Any], word: str, *, case_insensitive: bool) -> Any:
    if not mapping or not word:
        return None
    found = mapping.get(word)
    if found is not None or not case_insensitive:
        return found
    lowered = word.lower()
    for key, cmd in mapping.items():
        if key.lower() == lowered:
            return cmd
    return None


def resolve_command_from_text(
    bot: Any,
    command_text: str,
    *,
    prefixes: Iterable[str] = (),
) -> tuple[Optional[Any], str, Optional[str]]:
    """Resolve a text command line (including aliases and subcommands) to its leaf ``Command``."""
    raw = (command_text or "").strip()
    if not raw:
        return None, "", None

    sorted_prefixes = sorted((p for p in prefixes if p), key=len, reverse=True)
    for prefix in sorted_prefixes:
        if raw.startswith(prefix):
            raw = raw[len(prefix) :].lstrip()
            break

    if not raw:
        return None, "", None

    view = StringView(raw)
    view.skip_ws()
    first = view.get_word()
    if not first:
        return None, "", None

    bot_ci = bool(getattr(bot, "case_insensitive", False))
    current = _lookup_command(getattr(bot, "all_commands", {}) or {}, first, case_insensitive=bot_ci)
    if current is None:
        return None, "", None

    while hasattr(current, "all_commands"):
        view.skip_ws()
        saved_index = view.index
        saved_prev = view.previous
        next_word = view.get_word()
        if not next_word:
            break
        sub_map = getattr(current, "all_commands", {}) or {}
        cmd_ci = bool(getattr(current, "case_insensitive", bot_ci))
        child = _lookup_command(sub_map, next_word, case_insensitive=cmd_ci)
        if child is None:
            view.index = saved_index
            view.previous = saved_prev
            break
        current = child

    qname = getattr(current, "qualified_name", None) or getattr(current, "name", "")
    cog = getattr(current, "cog", None)
    cog_name = getattr(current, "cog_name", None) or (type(cog).__name__ if cog is not None else None)
    return current, str(qname), cog_name


class _NoopTyping:
    async def __aenter__(self) -> "_NoopTyping":
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False


class _CapturedMessage:
    """Handle returned from ``CapturedContext.send`` in silent capture mode."""

    def __init__(
        self,
        *,
        msg_id: int,
        channel: Any,
        guild: Any,
        author: Any,
        entry: dict[str, Any],
    ) -> None:
        self.id = msg_id
        self.channel = channel
        self.guild = guild
        self.author = author
        self._entry = entry
        self.created_at = datetime.now(timezone.utc)
        self.content = entry.get("content") or ""
        self.embeds = []
        self.reactions: list[str] = []
        self.deleted = False

    async def edit(self, *, content: Any = discord.utils.MISSING, embed: Any = discord.utils.MISSING, embeds: Any = discord.utils.MISSING, **_kwargs: Any) -> "_CapturedMessage":
        if content is not discord.utils.MISSING:
            text = str(content) if content is not None else None
            self.content = text or ""
            self._entry["content"] = text
        if embed is not discord.utils.MISSING:
            self._entry["embeds"] = [serialize_embed(embed)] if embed is not None else []
        if embeds is not discord.utils.MISSING:
            self._entry["embeds"] = [serialize_embed(e) for e in (embeds or []) if e is not None]
        self._entry["edited"] = True
        return self

    async def delete(self, *, delay: Optional[float] = None) -> None:  # noqa: ARG002
        self.deleted = True
        self._entry["deleted"] = True

    async def add_reaction(self, emoji: Any) -> None:
        text = str(emoji)
        self.reactions.append(text)
        self._entry.setdefault("reactions", []).append(text)

    async def remove_reaction(self, emoji: Any, _member: Any) -> None:
        text = str(emoji)
        with contextlib.suppress(ValueError):
            self.reactions.remove(text)
            self._entry.get("reactions", []).remove(text)

    async def clear_reactions(self) -> None:
        self.reactions.clear()
        self._entry["reactions"] = []


class _SyntheticMessage:
    """Synthetic ``discord.Message`` backing ``CapturedContext`` for MCP invocations."""

    def __init__(
        self,
        *,
        bot: Any,
        content: str,
        author: Any,
        channel: Any,
        guild: Any = None,
        reaction_sink: Optional[list[str]] = None,
    ) -> None:
        self.id = _next_synthetic_id()
        self.content = content
        self.clean_content = content
        self.author = author
        self.channel = channel
        self.guild = guild
        self._state = getattr(bot, "_connection", None)
        self.created_at = datetime.now(timezone.utc)
        self.edited_at = None
        self.attachments: list[Any] = []
        self.embeds: list[Any] = []
        self.stickers: list[Any] = []
        self.reactions: list[Any] = []
        self.reference = None
        self.type = discord.MessageType.default
        self.flags = discord.MessageFlags() if hasattr(discord, "MessageFlags") else 0
        self.mention_everyone = False
        self.pinned = False
        self.tts = False
        self.jump_url = ""
        self.webhook_id = None
        self.application_id = None
        self._reaction_sink = reaction_sink if reaction_sink is not None else []

        self.mentions = self._resolve_user_mentions(bot, guild, content)
        self.role_mentions = self._resolve_role_mentions(guild, content)
        self.channel_mentions = self._resolve_channel_mentions(guild, content)

    @staticmethod
    def _resolve_user_mentions(bot: Any, guild: Any, content: str) -> list[Any]:
        out: list[Any] = []
        seen: set[int] = set()
        for raw_id in _USER_MENTION_RE.findall(content or ""):
            uid = int(raw_id)
            if uid in seen:
                continue
            target = guild.get_member(uid) if guild is not None else None
            if target is None and hasattr(bot, "get_user"):
                target = bot.get_user(uid)
            if target is not None:
                seen.add(uid)
                out.append(target)
        return out

    @staticmethod
    def _resolve_role_mentions(guild: Any, content: str) -> list[Any]:
        if guild is None or not hasattr(guild, "get_role"):
            return []
        out: list[Any] = []
        seen: set[int] = set()
        for raw_id in _ROLE_MENTION_RE.findall(content or ""):
            rid = int(raw_id)
            if rid in seen:
                continue
            role = guild.get_role(rid)
            if role is not None:
                seen.add(rid)
                out.append(role)
        return out

    @staticmethod
    def _resolve_channel_mentions(guild: Any, content: str) -> list[Any]:
        if guild is None:
            return []
        out: list[Any] = []
        seen: set[int] = set()
        for raw_id in _CHANNEL_MENTION_RE.findall(content or ""):
            cid = int(raw_id)
            if cid in seen:
                continue
            ch = (
                guild.get_channel_or_thread(cid)
                if hasattr(guild, "get_channel_or_thread")
                else guild.get_channel(cid)
            )
            if ch is not None:
                seen.add(cid)
                out.append(ch)
        return out

    async def add_reaction(self, emoji: Any) -> None:
        self._reaction_sink.append(str(emoji))

    async def remove_reaction(self, emoji: Any, _member: Any) -> None:
        with contextlib.suppress(ValueError):
            self._reaction_sink.remove(str(emoji))

    async def clear_reactions(self) -> None:
        self._reaction_sink.clear()

    async def delete(self, **_kwargs: Any) -> None:
        return None

    async def edit(self, **kwargs: Any) -> "_SyntheticMessage":
        if "content" in kwargs and kwargs["content"] is not None:
            self.content = str(kwargs["content"])
        return self


class CapturedContext(_BaseContext):
    """Redbot ``commands.Context`` subclass that captures replies and prevents interactive hangs."""

    def __init__(self, **attrs: Any) -> None:
        super().__init__(**attrs)
        self.deliver_to_channel: bool = False
        self.captured_messages: list[dict[str, Any]] = []
        self.captured_reactions: list[str] = []

    def init_capture(self, *, deliver_to_channel: bool = False) -> "CapturedContext":
        self.deliver_to_channel = bool(deliver_to_channel)
        if not hasattr(self, "captured_messages") or self.captured_messages is None:
            self.captured_messages = []
        if not hasattr(self, "captured_reactions") or self.captured_reactions is None:
            self.captured_reactions = []
        return self

    async def send(self, content: Any = None, **kwargs: Any) -> Any:
        _filter = kwargs.pop("filter", None)
        text = None if content is None else str(content)
        if _filter and text:
            text = _filter(text)

        embed = kwargs.get("embed")
        embeds = kwargs.get("embeds")
        file = kwargs.get("file")
        files = kwargs.get("files")
        view = kwargs.get("view")

        serialized_embeds: list[dict[str, Any]] = []
        if embed is not None:
            serialized_embeds.append(serialize_embed(embed))
        if embeds:
            for item in embeds:
                if item is not None:
                    serialized_embeds.append(serialize_embed(item))

        file_names: list[str] = []
        if file is not None:
            file_names.append(str(getattr(file, "filename", "attachment")))
        if files:
            for item in files:
                file_names.append(str(getattr(item, "filename", "attachment")))

        entry: dict[str, Any] = {
            "content": text,
            "embeds": serialized_embeds,
            "files": file_names,
            "reactions": [],
            "edited": False,
            "deleted": False,
        }
        self.captured_messages.append(entry)

        if self.deliver_to_channel:
            send_kwargs = dict(kwargs)
            send_kwargs.pop("ephemeral", None)
            if text is not None:
                send_kwargs["content"] = text
            for opt in ("embed", "embeds", "file", "files", "view"):
                if opt in send_kwargs and send_kwargs[opt] is None:
                    send_kwargs.pop(opt)
            return await self.channel.send(**send_kwargs)

        # Prevent Redbot SimpleMenu / View loops from blocking until timeout in silent capture mode.
        if view is not None:
            source = getattr(view, "source", None)
            entries = getattr(source, "entries", None)
            if entries and len(entries) > 1:
                pages_preview: list[Any] = []
                for page in list(entries)[:5]:
                    if isinstance(page, dict) or isinstance(page, str):
                        pages_preview.append(page)
                    elif hasattr(page, "fields") or hasattr(page, "description") or hasattr(page, "title"):
                        pages_preview.append(serialize_embed(page))
                    else:
                        pages_preview.append(str(page))
                entry["menu_pages"] = pages_preview
            stop = getattr(view, "stop", None)
            if callable(stop):
                stop()

        return _CapturedMessage(
            msg_id=_next_synthetic_id(),
            channel=self.channel,
            guild=self.guild,
            author=self.me or getattr(self.bot, "user", None),
            entry=entry,
        )

    async def reply(self, content: Any = None, **kwargs: Any) -> Any:
        # Synthetic message IDs are not backed by Discord API messages.
        kwargs.pop("mention_author", None)
        return await self.send(content=content, **kwargs)

    async def send_interactive(
        self,
        messages: Iterable[str],
        box_lang: Optional[str] = None,
        timeout: int = 60,  # noqa: ARG002
        join_character: str = "",  # noqa: ARG002
    ) -> list[Any]:
        sent: list[Any] = []
        for item in messages:
            text = str(item)
            if box_lang is not None:
                text = f"```{box_lang}\n{text}\n```"
            sent.append(await self.send(text))
        return sent

    async def react_quietly(self, reaction: Any, *, message: Optional[str] = None) -> bool:  # noqa: ARG002
        self.captured_reactions.append(str(reaction))
        return True

    async def tick(self, *, message: Optional[str] = None) -> bool:  # noqa: ARG002
        self.captured_reactions.append("\N{WHITE HEAVY CHECK MARK}")
        return True

    def typing(self, *, ephemeral: bool = False) -> Any:
        if not self.deliver_to_channel:
            return _NoopTyping()
        return super().typing(ephemeral=ephemeral)


def _parse_int_id(raw: Any, field_name: str) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field_name}: {raw!r}") from exc


def _parse_optional_int_id(raw: Any, field_name: str) -> Optional[int]:
    if raw is None or str(raw).strip() == "":
        return None
    return _parse_int_id(raw, field_name)


def _parse_hex_color(raw: Any) -> discord.Color:
    cleaned = str(raw or "").strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color {raw!r}; expected '#RRGGBB'")
    return discord.Color(int(cleaned, 16))


def _serialize_author(author: Any) -> dict[str, Any]:
    return {
        "id": str(getattr(author, "id", "")),
        "name": str(getattr(author, "name", "")),
        "display_name": str(getattr(author, "display_name", getattr(author, "name", ""))),
        "bot": bool(getattr(author, "bot", False)),
    }


def _serialize_parameter(param: Any) -> dict[str, Any]:
    default = getattr(param, "default", None)
    required = default is getattr(param, "empty", object())
    default_repr = None if required else repr(default)
    ann = getattr(param, "annotation", None)
    ann_name = getattr(ann, "__name__", None) or (str(ann) if ann not in (None, getattr(param, "empty", None)) else None)
    return {
        "name": str(getattr(param, "name", "")),
        "kind": str(getattr(getattr(param, "kind", None), "name", getattr(param, "kind", ""))),
        "required": bool(required),
        "default": default_repr,
        "type": ann_name,
    }


class RedbotMCPBridge:
    """Executes MCP inspection, discovery, command invocation, and write tools against Redbot."""

    def __init__(
        self,
        bot: Any,
        *,
        get_mcp_policy: Callable[[], MCPPolicy],
        get_guild_mcp_policy: Optional[Callable[[int], MCPPolicy]] = None,
        get_secrets: Optional[Callable[[], Iterable[Optional[str]]]] = None,
    ) -> None:
        self.bot = bot
        self._get_mcp_policy = get_mcp_policy
        self._get_guild_mcp_policy = get_guild_mcp_policy
        self._get_secrets = get_secrets or (lambda: ())

    def _resolve_policy(self, guild_id: Optional[int] = None) -> MCPPolicy:
        global_policy = self._get_mcp_policy()
        if not global_policy.enabled:
            return MCPPolicy(enabled=False, command_mode="disabled")
        if guild_id is None or self._get_guild_mcp_policy is None:
            return global_policy
        return resolve_effective_mcp_policy(global_policy, self._get_guild_mcp_policy(int(guild_id)))

    @staticmethod
    def _policy_summary(policy: MCPPolicy) -> dict[str, Any]:
        return {
            "enabled": policy.enabled,
            "command_mode": policy.command_mode,
            "allow_discord_writes": policy.allow_discord_writes,
            "default_deliver_to_channel": policy.default_deliver_to_channel,
            "allowed_cogs": list(policy.allowed_cogs),
            "denied_cogs": list(policy.denied_cogs),
            "allowed_commands": list(policy.allowed_commands),
            "denied_commands": list(policy.denied_commands),
        }

    def _disabled_error(self, guild_id: Optional[int] = None) -> dict[str, Any]:
        global_policy = self._get_mcp_policy()
        if not global_policy.enabled or guild_id is None:
            return {"ok": False, "error": "MCP endpoint is disabled."}
        return {
            "ok": False,
            "error": (
                f"MCP is disabled for guild {guild_id}. "
                "The bot owner can enable it in that server with '[p]hermes mcp toggle'."
            ),
        }

    def _collect_secrets(self) -> list[Optional[str]]:
        values = list(self._get_secrets())
        http_tok = getattr(getattr(self.bot, "http", None), "token", None)
        if http_tok:
            values.append(http_tok)
        return values

    def _scrub(self, payload: Any) -> Any:
        return scrub_obj(payload, self._collect_secrets())

    async def execute_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Dispatch an MCP tool call and scrub any configured secrets from its result."""
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"ok": False, "error": f"Unknown tool: {name}"}, True
        try:
            result, is_error = await handler(arguments)
        except Exception as exc:
            err_msg = scrub_secrets(str(exc), self._collect_secrets())
            log.debug("MCP tool %s failed: %s", name, err_msg, exc_info=True)
            return {"ok": False, "error": err_msg}, True
        return self._scrub(result), is_error

    # ── Helpers ──────────────────────────────────────────────────────────

    def _get_guild_or_error(self, raw_guild_id: Any) -> tuple[Any, Optional[dict[str, Any]]]:
        try:
            gid = _parse_int_id(raw_guild_id, "guild_id")
        except ValueError as exc:
            return None, {"ok": False, "error": str(exc)}
        guild = self.bot.get_guild(gid)
        if guild is None:
            return None, {"ok": False, "error": f"Guild not found: {gid}"}
        return guild, None

    async def _resolve_channel(self, raw_channel_id: Any) -> Any:
        cid = _parse_int_id(raw_channel_id, "channel_id")
        ch = self.bot.get_channel(cid)
        if ch is not None:
            return ch
        with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
            return await self.bot.fetch_channel(cid)
        return None

    @staticmethod
    def _pick_default_guild_channel(guild: Any) -> Any:
        me = getattr(guild, "me", None)

        def _usable(ch: Any) -> bool:
            if ch is None or me is None or not hasattr(ch, "permissions_for"):
                return ch is not None
            perms = ch.permissions_for(me)
            return bool(getattr(perms, "view_channel", True) and getattr(perms, "send_messages", True))

        sys_ch = getattr(guild, "system_channel", None)
        if _usable(sys_ch):
            return sys_ch
        text_channels = list(getattr(guild, "text_channels", ()) or ())
        for ch in text_channels:
            if _usable(ch):
                return ch
        return text_channels[0] if text_channels else None

    async def _resolve_actor(self, raw_actor_id: Any, guild: Any) -> tuple[Any, Optional[str]]:
        if raw_actor_id is not None and str(raw_actor_id).strip() != "":
            uid = _parse_int_id(raw_actor_id, "actor_user_id")
        else:
            owner_ids = list(getattr(self.bot, "owner_ids", ()) or ())
            if owner_ids:
                uid = int(owner_ids[0])
            elif getattr(self.bot, "owner_id", None) is not None:
                uid = int(self.bot.owner_id)
            else:
                return None, "No actor_user_id specified and bot has no configured owner_id"

        if guild is not None:
            member = guild.get_member(uid)
            if member is None and hasattr(guild, "fetch_member"):
                with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                    member = await guild.fetch_member(uid)
            if member is None:
                return None, f"Actor user {uid} is not a member of guild {guild.id}"
            return member, None

        user = self.bot.get_user(uid) if hasattr(self.bot, "get_user") else None
        if user is None and hasattr(self.bot, "fetch_user"):
            with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                user = await self.bot.fetch_user(uid)
        if user is None:
            return None, f"Actor user not found: {uid}"
        return user, None

    # ── Read / Inspection Tools ──────────────────────────────────────────

    async def _tool_redbot_list_guilds(self, _args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        global_policy = self._get_mcp_policy()
        if not global_policy.enabled:
            return self._disabled_error(), True

        bot_user = getattr(self.bot, "user", None)
        owner_ids = sorted(int(oid) for oid in (getattr(self.bot, "owner_ids", ()) or ()))
        if not owner_ids and getattr(self.bot, "owner_id", None) is not None:
            owner_ids = [int(self.bot.owner_id)]

        guilds_out = []
        for g in getattr(self.bot, "guilds", ()) or ():
            g_policy = self._resolve_policy(g.id)
            if self._get_guild_mcp_policy is not None and not g_policy.enabled:
                continue
            guilds_out.append(
                {
                    "id": str(g.id),
                    "name": str(g.name),
                    "member_count": getattr(g, "member_count", len(getattr(g, "members", ()) or ())),
                    "owner_id": str(getattr(g, "owner_id", "")) if getattr(g, "owner_id", None) else None,
                    "mcp_policy": self._policy_summary(g_policy),
                }
            )

        return (
            {
                "ok": True,
                "bot": {
                    "id": str(getattr(bot_user, "id", "")) if bot_user else None,
                    "name": getattr(bot_user, "name", None) if bot_user else None,
                    "owner_ids": [str(oid) for oid in owner_ids],
                },
                "loaded_cogs": sorted((getattr(self.bot, "cogs", {}) or {}).keys()),
                "mcp_policy": self._policy_summary(global_policy),
                "guilds": guilds_out,
            },
            False,
        )

    async def _tool_redbot_get_guild_info(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True

        guild, err = self._get_guild_or_error(args.get("guild_id"))
        if err is not None:
            return err, True
        policy = self._resolve_policy(guild.id)
        if not policy.enabled:
            return self._disabled_error(guild.id), True

        text_channels = [
            {
                "id": str(ch.id),
                "name": str(ch.name),
                "category_id": str(ch.category_id) if getattr(ch, "category_id", None) else None,
                "topic": getattr(ch, "topic", None),
                "position": getattr(ch, "position", 0),
            }
            for ch in (getattr(guild, "text_channels", ()) or ())
        ]
        voice_channels = []
        for vc in getattr(guild, "voice_channels", ()) or ():
            connected = []
            for m in getattr(vc, "members", ()) or ():
                voice_state = getattr(m, "voice", None)
                connected.append(
                    {
                        "id": str(m.id),
                        "name": str(m.name),
                        "display_name": str(getattr(m, "display_name", m.name)),
                        "bot": bool(getattr(m, "bot", False)),
                        "muted": bool(getattr(voice_state, "mute", False) or getattr(voice_state, "self_mute", False)),
                        "deafened": bool(getattr(voice_state, "deaf", False) or getattr(voice_state, "self_deaf", False)),
                    }
                )
            voice_channels.append(
                {
                    "id": str(vc.id),
                    "name": str(vc.name),
                    "category_id": str(vc.category_id) if getattr(vc, "category_id", None) else None,
                    "connected_members": connected,
                }
            )
        categories = [
            {"id": str(cat.id), "name": str(cat.name), "position": getattr(cat, "position", 0)}
            for cat in (getattr(guild, "categories", ()) or ())
        ]
        threads = [
            {
                "id": str(th.id),
                "name": str(th.name),
                "parent_id": str(getattr(th, "parent_id", "")) if getattr(th, "parent_id", None) else None,
            }
            for th in (getattr(guild, "threads", ()) or ())
        ]
        roles = [
            {
                "id": str(r.id),
                "name": str(r.name),
                "position": getattr(r, "position", 0),
                "color": str(getattr(r, "color", "")),
                "managed": bool(getattr(r, "managed", False)),
                "mentionable": bool(getattr(r, "mentionable", False)),
            }
            for r in (getattr(guild, "roles", ()) or ())
        ]

        out: dict[str, Any] = {
            "ok": True,
            "guild": {
                "id": str(guild.id),
                "name": str(guild.name),
                "member_count": getattr(guild, "member_count", len(getattr(guild, "members", ()) or ())),
                "owner_id": str(getattr(guild, "owner_id", "")) if getattr(guild, "owner_id", None) else None,
            },
            "mcp_policy": self._policy_summary(policy),
            "categories": categories,
            "text_channels": text_channels,
            "voice_channels": voice_channels,
            "active_threads": threads,
            "roles": roles,
        }

        if args.get("include_members"):
            query = str(args.get("member_query") or "").strip().lower()
            try:
                limit = max(1, min(100, int(args.get("member_limit") or 50)))
            except (TypeError, ValueError):
                limit = 50
            members_out = []
            for m in getattr(guild, "members", ()) or ():
                m_name = str(getattr(m, "name", ""))
                m_disp = str(getattr(m, "display_name", m_name))
                if query and query not in m_name.lower() and query not in m_disp.lower():
                    continue
                v_state = getattr(m, "voice", None)
                v_ch = getattr(v_state, "channel", None) if v_state else None
                members_out.append(
                    {
                        "id": str(m.id),
                        "name": m_name,
                        "display_name": m_disp,
                        "bot": bool(getattr(m, "bot", False)),
                        "roles": [str(r.id) for r in (getattr(m, "roles", ()) or ())],
                        "voice_channel_id": str(v_ch.id) if v_ch is not None else None,
                    }
                )
                if len(members_out) >= limit:
                    break
            out["members"] = members_out

        return out, False

    async def _tool_redbot_get_channel_history(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True

        channel = await self._resolve_channel(args.get("channel_id"))
        if channel is None:
            return {"ok": False, "error": f"Channel not found: {args.get('channel_id')}"}, True
        ch_guild = getattr(channel, "guild", None)
        ch_gid = ch_guild.id if ch_guild is not None else None
        policy = self._resolve_policy(ch_gid)
        if not policy.enabled:
            return self._disabled_error(ch_gid), True
        if not hasattr(channel, "history"):
            return {"ok": False, "error": f"Channel {channel.id} does not support message history"}, True

        try:
            limit = max(1, min(100, int(args.get("limit") or 20)))
        except (TypeError, ValueError):
            limit = 20

        before = None
        before_raw = args.get("before_message_id")
        if before_raw:
            before_id = _parse_int_id(before_raw, "before_message_id")
            before = discord.Object(id=before_id)

        messages: list[dict[str, Any]] = []
        try:
            async for msg in channel.history(limit=limit, before=before, oldest_first=False):
                ref = getattr(msg, "reference", None)
                messages.append(
                    {
                        "id": str(msg.id),
                        "author": _serialize_author(msg.author),
                        "created_at": msg.created_at.isoformat() if getattr(msg, "created_at", None) else None,
                        "content": getattr(msg, "content", "") or "",
                        "embeds": [serialize_embed(e) for e in (getattr(msg, "embeds", ()) or ())],
                        "attachments": [
                            {
                                "filename": str(getattr(a, "filename", "")),
                                "content_type": getattr(a, "content_type", None),
                                "size": getattr(a, "size", None),
                            }
                            for a in (getattr(msg, "attachments", ()) or ())
                        ],
                        "reply_to_message_id": str(ref.message_id) if ref and getattr(ref, "message_id", None) else None,
                    }
                )
        except (discord.Forbidden, discord.HTTPException) as exc:
            return {"ok": False, "error": f"Failed fetching history: {exc}"}, True

        messages.reverse()
        guild = getattr(channel, "guild", None)
        return (
            {
                "ok": True,
                "channel_id": str(channel.id),
                "channel_name": getattr(channel, "name", None),
                "guild_id": str(guild.id) if guild is not None else None,
                "messages": messages,
            },
            False,
        )

    # ── Cog & Command Discovery Tools ────────────────────────────────────

    async def _tool_redbot_list_cogs(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True
        guild_id = _parse_optional_int_id(args.get("guild_id"), "guild_id")
        policy = self._resolve_policy(guild_id)
        if not policy.enabled:
            return self._disabled_error(guild_id), True

        all_cmds = list(self.bot.walk_commands())
        counts: dict[str, int] = {}
        allowed_counts: dict[str, int] = {}
        for cmd in all_cmds:
            cname = getattr(cmd, "cog_name", None) or "(no_cog)"
            counts[cname] = counts.get(cname, 0) + 1
            decision = evaluate_mcp_command(
                getattr(cmd, "qualified_name", cmd.name),
                None if cname == "(no_cog)" else cname,
                policy,
            )
            if decision.allowed:
                allowed_counts[cname] = allowed_counts.get(cname, 0) + 1

        cogs_out = []
        for cog_name in sorted((getattr(self.bot, "cogs", {}) or {}).keys(), key=str.lower):
            cog_obj = self.bot.cogs[cog_name]
            doc = (getattr(cog_obj, "__doc__", None) or "").strip().splitlines()
            cogs_out.append(
                {
                    "name": cog_name,
                    "description": doc[0].strip() if doc else "",
                    "command_count": counts.get(cog_name, 0),
                    "allowed_commands_count": allowed_counts.get(cog_name, 0),
                }
            )

        return (
            {
                "ok": True,
                "guild_id": str(guild_id) if guild_id is not None else None,
                "command_mode": policy.command_mode,
                "cogs": cogs_out,
            },
            False,
        )

    async def _tool_redbot_list_commands(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True
        guild_id = _parse_optional_int_id(args.get("guild_id"), "guild_id")
        policy = self._resolve_policy(guild_id)
        if not policy.enabled:
            return self._disabled_error(guild_id), True

        cog_filter = str(args.get("cog") or "").strip().lower()
        query = str(args.get("query") or "").strip().lower()
        include_sub = True if args.get("include_subcommands") is None else bool(args.get("include_subcommands"))
        include_hidden = bool(args.get("include_hidden", False))

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cmd in self.bot.walk_commands():
            if not include_hidden and getattr(cmd, "hidden", False):
                continue
            if not include_sub and getattr(cmd, "parent", None) is not None:
                continue
            qname = str(getattr(cmd, "qualified_name", getattr(cmd, "name", "")))
            if qname in seen:
                continue
            seen.add(qname)

            cname = getattr(cmd, "cog_name", None)
            if cog_filter and (cname or "").lower() != cog_filter:
                continue

            aliases = list(getattr(cmd, "aliases", ()) or ())
            brief = str(getattr(cmd, "short_doc", None) or getattr(cmd, "help", "") or "").splitlines()
            brief_line = brief[0].strip() if brief else ""
            if query:
                haystack = " ".join([qname, *aliases, brief_line]).lower()
                if query not in haystack:
                    continue

            decision = evaluate_mcp_command(qname, cname, policy)
            items.append(
                {
                    "qualified_name": qname,
                    "aliases": aliases,
                    "cog": cname,
                    "is_group": hasattr(cmd, "all_commands"),
                    "signature": str(getattr(cmd, "signature", "") or ""),
                    "brief": brief_line,
                    "allowed_by_mcp": decision.allowed,
                    "policy_reason": decision.reason,
                }
            )

        items.sort(key=lambda item: item["qualified_name"])
        return (
            {
                "ok": True,
                "guild_id": str(guild_id) if guild_id is not None else None,
                "count": len(items),
                "commands": items,
            },
            False,
        )

    async def _tool_redbot_get_command_help(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True
        guild_id = _parse_optional_int_id(args.get("guild_id"), "guild_id")
        policy = self._resolve_policy(guild_id)
        if not policy.enabled:
            return self._disabled_error(guild_id), True

        raw_cmd = str(args.get("command") or "").strip()
        if not raw_cmd:
            return {"ok": False, "error": "command is required"}, True

        target_guild = self.bot.get_guild(guild_id) if guild_id is not None else None
        prefixes = await self._valid_prefixes(target_guild)
        cmd, qname, cname = resolve_command_from_text(self.bot, raw_cmd, prefixes=prefixes)
        if cmd is None:
            return {"ok": False, "error": f"Unknown Redbot command: {raw_cmd}"}, True

        params = [
            _serialize_parameter(param)
            for param in (getattr(cmd, "clean_params", {}) or {}).values()
        ]
        subcommands = []
        if hasattr(cmd, "all_commands"):
            seen_sub: set[str] = set()
            for sub in (cmd.all_commands or {}).values():
                sqname = str(getattr(sub, "qualified_name", getattr(sub, "name", "")))
                if sqname in seen_sub:
                    continue
                seen_sub.add(sqname)
                sub_dec = evaluate_mcp_command(sqname, cname, policy)
                sub_brief = str(getattr(sub, "short_doc", None) or getattr(sub, "help", "") or "").splitlines()
                subcommands.append(
                    {
                        "qualified_name": sqname,
                        "signature": str(getattr(sub, "signature", "") or ""),
                        "brief": sub_brief[0].strip() if sub_brief else "",
                        "allowed_by_mcp": sub_dec.allowed,
                        "policy_reason": sub_dec.reason,
                    }
                )
            subcommands.sort(key=lambda s: s["qualified_name"])

        decision = evaluate_mcp_command(qname, cname, policy)
        return (
            {
                "ok": True,
                "guild_id": str(guild_id) if guild_id is not None else None,
                "qualified_name": qname,
                "aliases": list(getattr(cmd, "aliases", ()) or ()),
                "cog": cname,
                "signature": str(getattr(cmd, "signature", "") or ""),
                "help": str(getattr(cmd, "help", None) or getattr(cmd, "description", None) or ""),
                "parameters": params,
                "subcommands": subcommands,
                "allowed_by_mcp": decision.allowed,
                "policy_reason": decision.reason,
            },
            False,
        )

    async def _valid_prefixes(self, guild: Any) -> list[str]:
        fn = getattr(self.bot, "get_valid_prefixes", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                prefixes = await fn(guild)
                if prefixes:
                    return [str(p) for p in prefixes if p]
        return ["!"]

    @staticmethod
    def _strip_prefix(raw_text: str, prefixes: Iterable[str]) -> tuple[str, str]:
        cleaned = (raw_text or "").strip()
        prefix_list = [p for p in prefixes if p]
        for p in sorted(prefix_list, key=len, reverse=True):
            if cleaned.startswith(p):
                cleaned = cleaned[len(p) :].lstrip()
                return cleaned, p
        plain = [p for p in prefix_list if not p.startswith("<@")]
        return cleaned, (plain[0] if plain else (prefix_list[0] if prefix_list else "!"))

    # ── General Cog Command Execution ────────────────────────────────────

    async def _tool_redbot_run_command(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True
        if getattr(self.bot, "user", None) is None:
            return {"ok": False, "error": "Redbot is not ready yet (bot user unavailable)."}, True

        raw_command = str(args.get("command") or "").strip()
        if not raw_command:
            return {"ok": False, "error": "command is required"}, True

        explicit_channel = None
        if args.get("channel_id"):
            explicit_channel = await self._resolve_channel(args.get("channel_id"))
            if explicit_channel is None:
                return {"ok": False, "error": f"Unknown channel_id: {args.get('channel_id')}"}, True

        guild = None
        if args.get("guild_id"):
            guild, err = self._get_guild_or_error(args.get("guild_id"))
            if err is not None:
                return err, True
            if (
                explicit_channel is not None
                and getattr(explicit_channel, "guild", None) is not None
                and explicit_channel.guild.id != guild.id
            ):
                return {"ok": False, "error": "channel_id does not belong to guild_id"}, True
        elif explicit_channel is not None and getattr(explicit_channel, "guild", None) is not None:
            guild = explicit_channel.guild
        elif self._get_guild_mcp_policy is not None:
            enabled_guilds = [
                g
                for g in (getattr(self.bot, "guilds", ()) or ())
                if self._resolve_policy(g.id).enabled
            ]
            if len(enabled_guilds) == 1:
                guild = enabled_guilds[0]
        elif len(getattr(self.bot, "guilds", ()) or ()) == 1:
            guild = self.bot.guilds[0]

        target_gid = guild.id if guild is not None else None
        policy = self._resolve_policy(target_gid)
        if not policy.enabled:
            return self._disabled_error(target_gid), True

        prefixes = await self._valid_prefixes(guild)
        cmd_text, invoke_prefix = self._strip_prefix(raw_command, prefixes)
        if not cmd_text:
            return {"ok": False, "error": "command cannot be only a prefix"}, True

        leaf_cmd, canonical_qname, cog_name = resolve_command_from_text(self.bot, cmd_text)
        if leaf_cmd is None:
            return {"ok": False, "error": f"Unknown Redbot command: {cmd_text}"}, True

        decision = evaluate_mcp_command(canonical_qname, cog_name, policy)
        if not decision.allowed:
            return (
                {
                    "ok": False,
                    "error": f"Blocked by MCP policy ({decision.reason}): {canonical_qname}",
                    "command": canonical_qname,
                    "cog": cog_name,
                    "policy_reason": decision.reason,
                },
                True,
            )

        actor, actor_err = await self._resolve_actor(args.get("actor_user_id"), guild)
        if actor_err is not None:
            return {"ok": False, "error": actor_err}, True

        is_owner = bool(await self.bot.is_owner(actor))
        if not is_mcp_actor_allowed(actor.id, is_owner=is_owner, policy=policy):
            return {"ok": False, "error": f"Actor user {actor.id} is not authorized by MCP policy"}, True

        channel = explicit_channel
        if channel is None:
            if guild is not None:
                channel = self._pick_default_guild_channel(guild)
                if channel is None:
                    return {"ok": False, "error": f"No usable text channel found in guild {guild.id}"}, True
            else:
                if not hasattr(actor, "create_dm"):
                    return {"ok": False, "error": "Cannot resolve DM channel for actor without guild_id or channel_id"}, True
                channel = await actor.create_dm()

        deliver = (
            policy.default_deliver_to_channel
            if args.get("deliver_to_channel") is None
            else bool(args.get("deliver_to_channel"))
        )
        timeout = policy.command_timeout
        if args.get("timeout") is not None:
            with contextlib.suppress(TypeError, ValueError):
                timeout = max(1.0, min(60.0, float(args.get("timeout"))))

        reactions: list[str] = []
        synth_msg = _SyntheticMessage(
            bot=self.bot,
            content=f"{invoke_prefix}{cmd_text}",
            author=actor,
            channel=channel,
            guild=guild,
            reaction_sink=reactions,
        )
        ctx = await self.bot.get_context(synth_msg, cls=CapturedContext)
        ctx.init_capture(deliver_to_channel=deliver)
        if reactions:
            ctx.captured_reactions.extend(reactions)
        synth_msg._reaction_sink = ctx.captured_reactions

        if ctx.command is None:
            return {"ok": False, "error": f"Could not parse command context for: {cmd_text}"}, True

        # Defense-in-depth re-check on the parsed root command as well.
        root_decision = evaluate_mcp_command(
            getattr(ctx.command, "qualified_name", ctx.command.name),
            getattr(ctx.command, "cog_name", cog_name),
            policy,
        )
        if not root_decision.allowed:
            return (
                {
                    "ok": False,
                    "error": f"Blocked by MCP policy ({root_decision.reason}): {ctx.command.qualified_name}",
                    "command": ctx.command.qualified_name,
                    "policy_reason": root_decision.reason,
                },
                True,
            )

        timed_out = False
        error_msg: Optional[str] = None
        error_type: Optional[str] = None
        try:
            await ctx.command.can_run(ctx)
            invoke_task = asyncio.create_task(ctx.command.invoke(ctx))
            _, pending = await asyncio.wait({invoke_task}, timeout=timeout)
            if pending:
                invoke_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await invoke_task
                timed_out = True
                error_type = "TimeoutError"
                error_msg = f"Command timed out after {timeout:.1f}s"
            else:
                invoke_task.result()
        except asyncio.TimeoutError:
            timed_out = True
            error_type = "TimeoutError"
            error_msg = f"Command timed out after {timeout:.1f}s"
        except commands.CommandInvokeError as exc:
            orig = exc.original
            error_type = type(orig).__name__
            error_msg = str(orig) or str(exc)
        except commands.CommandError as exc:
            error_type = type(exc).__name__
            error_msg = str(exc)

        ok = error_msg is None and not timed_out
        return (
            {
                "ok": ok,
                "command": canonical_qname,
                "cog": cog_name,
                "guild_id": str(guild.id) if guild is not None else None,
                "channel_id": str(getattr(channel, "id", "")) if getattr(channel, "id", None) else None,
                "actor_user_id": str(actor.id),
                "deliver_to_channel": deliver,
                "messages": list(ctx.captured_messages),
                "reactions": list(ctx.captured_reactions),
                "timed_out": timed_out,
                "error_type": error_type,
                "error": error_msg,
            },
            not ok,
        )

    # ── Guarded Discord Write Tools ──────────────────────────────────────

    def _check_write_allowed(self, guild_id: Optional[int] = None) -> Optional[dict[str, Any]]:
        policy = self._resolve_policy(guild_id)
        if not policy.enabled:
            return self._disabled_error(guild_id)
        if not policy.allow_discord_writes:
            scope_hint = f" for guild {guild_id}" if guild_id is not None else ""
            return {
                "ok": False,
                "error": (
                    f"Blocked by MCP policy (allow_discord_writes=False{scope_hint}). "
                    "The bot owner can enable it with '[p]hermes mcp discordwrites on'."
                ),
            }
        return None

    async def _tool_redbot_send_message(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True

        channel = await self._resolve_channel(args.get("channel_id"))
        if channel is None:
            return {"ok": False, "error": f"Channel not found: {args.get('channel_id')}"}, True
        ch_guild = getattr(channel, "guild", None)
        denied = self._check_write_allowed(ch_guild.id if ch_guild is not None else None)
        if denied is not None:
            return denied, True
        content = str(args.get("content") or "")
        if not content.strip():
            return {"ok": False, "error": "content must not be empty"}, True
        if len(content) > 2000:
            return {"ok": False, "error": "Message exceeds Discord 2000-character limit"}, True

        kwargs: dict[str, Any] = {
            "content": content,
            "allowed_mentions": discord.AllowedMentions(
                everyone=False,
                roles=False,
                users=True,
                replied_user=True,
            ),
        }
        reply_raw = args.get("reply_to_message_id")
        if reply_raw:
            reply_id = _parse_int_id(reply_raw, "reply_to_message_id")
            kwargs["reference"] = discord.MessageReference(message_id=reply_id, channel_id=channel.id)

        try:
            sent = await channel.send(**kwargs)
        except (discord.Forbidden, discord.HTTPException) as exc:
            return {"ok": False, "error": f"Failed sending message: {exc}"}, True

        return (
            {
                "ok": True,
                "channel_id": str(channel.id),
                "message_id": str(sent.id),
            },
            False,
        )

    async def _tool_redbot_manage_role(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True

        guild, err = self._get_guild_or_error(args.get("guild_id"))
        if err is not None:
            return err, True
        denied = self._check_write_allowed(guild.id)
        if denied is not None:
            return denied, True

        action = str(args.get("action") or "").strip().lower()
        reason = str(args.get("reason") or "Hermes MCP action")

        try:
            if action in ("add", "remove"):
                uid = _parse_int_id(args.get("user_id"), "user_id")
                rid = _parse_int_id(args.get("role_id"), "role_id")
                member = guild.get_member(uid)
                if member is None and hasattr(guild, "fetch_member"):
                    member = await guild.fetch_member(uid)
                if member is None:
                    return {"ok": False, "error": f"Member not found: {uid}"}, True
                role = guild.get_role(rid)
                if role is None:
                    return {"ok": False, "error": f"Role not found: {rid}"}, True
                if action == "add":
                    await member.add_roles(role, reason=reason)
                else:
                    await member.remove_roles(role, reason=reason)
                return (
                    {
                        "ok": True,
                        "action": action,
                        "guild_id": str(guild.id),
                        "user_id": str(uid),
                        "role_id": str(role.id),
                        "role_name": str(role.name),
                    },
                    False,
                )

            if action == "create":
                name = str(args.get("name") or "").strip()
                if not name:
                    return {"ok": False, "error": "name is required for create"}, True
                create_kwargs: dict[str, Any] = {"name": name, "reason": reason}
                if args.get("color"):
                    create_kwargs["color"] = _parse_hex_color(args.get("color"))
                if args.get("hoist") is not None:
                    create_kwargs["hoist"] = bool(args.get("hoist"))
                if args.get("mentionable") is not None:
                    create_kwargs["mentionable"] = bool(args.get("mentionable"))
                role = await guild.create_role(**create_kwargs)
                return (
                    {
                        "ok": True,
                        "action": "create",
                        "guild_id": str(guild.id),
                        "role_id": str(role.id),
                        "role_name": str(role.name),
                    },
                    False,
                )

            if action == "delete":
                rid = _parse_int_id(args.get("role_id"), "role_id")
                role = guild.get_role(rid)
                if role is None:
                    return {"ok": False, "error": f"Role not found: {rid}"}, True
                role_name = str(role.name)
                await role.delete(reason=reason)
                return (
                    {
                        "ok": True,
                        "action": "delete",
                        "guild_id": str(guild.id),
                        "role_id": str(rid),
                        "role_name": role_name,
                    },
                    False,
                )

            return {"ok": False, "error": f"Unsupported role action: {action}"}, True
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, True
        except (discord.Forbidden, discord.HTTPException) as exc:
            return {"ok": False, "error": f"Role operation failed: {exc}"}, True

    async def _tool_redbot_manage_channel(self, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._get_mcp_policy().enabled:
            return self._disabled_error(), True

        guild, err = self._get_guild_or_error(args.get("guild_id"))
        if err is not None:
            return err, True
        denied = self._check_write_allowed(guild.id)
        if denied is not None:
            return denied, True

        action = str(args.get("action") or "").strip().lower()
        reason = str(args.get("reason") or "Hermes MCP action")

        try:
            category = None
            cat_id = _parse_optional_int_id(args.get("category_id"), "category_id")
            if cat_id is not None:
                category = guild.get_channel(cat_id)
                if category is None or not isinstance(category, discord.CategoryChannel):
                    return {"ok": False, "error": f"Category not found: {cat_id}"}, True

            if action == "create_text":
                name = str(args.get("name") or "").strip()
                if not name:
                    return {"ok": False, "error": "name is required for create_text"}, True
                create_kwargs: dict[str, Any] = {"name": name, "reason": reason}
                if category is not None:
                    create_kwargs["category"] = category
                if args.get("topic") is not None:
                    create_kwargs["topic"] = str(args.get("topic"))
                if args.get("slowmode_delay") is not None:
                    create_kwargs["slowmode_delay"] = max(0, min(21600, int(args.get("slowmode_delay"))))
                ch = await guild.create_text_channel(**create_kwargs)
                return (
                    {"ok": True, "action": action, "guild_id": str(guild.id), "channel_id": str(ch.id), "name": str(ch.name)},
                    False,
                )

            if action == "create_voice":
                name = str(args.get("name") or "").strip()
                if not name:
                    return {"ok": False, "error": "name is required for create_voice"}, True
                create_kwargs = {"name": name, "reason": reason}
                if category is not None:
                    create_kwargs["category"] = category
                vc = await guild.create_voice_channel(**create_kwargs)
                return (
                    {"ok": True, "action": action, "guild_id": str(guild.id), "channel_id": str(vc.id), "name": str(vc.name)},
                    False,
                )

            cid = _parse_int_id(args.get("channel_id"), "channel_id")
            channel = (
                guild.get_channel_or_thread(cid)
                if hasattr(guild, "get_channel_or_thread")
                else guild.get_channel(cid)
            )
            if channel is None:
                return {"ok": False, "error": f"Channel {cid} not found in guild {guild.id}"}, True

            if action == "edit":
                edit_kwargs: dict[str, Any] = {"reason": reason}
                if args.get("name") is not None:
                    edit_kwargs["name"] = str(args.get("name"))
                if args.get("topic") is not None:
                    edit_kwargs["topic"] = str(args.get("topic"))
                if args.get("slowmode_delay") is not None:
                    edit_kwargs["slowmode_delay"] = max(0, min(21600, int(args.get("slowmode_delay"))))
                if category is not None:
                    edit_kwargs["category"] = category
                await channel.edit(**edit_kwargs)
                return (
                    {"ok": True, "action": "edit", "guild_id": str(guild.id), "channel_id": str(channel.id), "name": str(channel.name)},
                    False,
                )

            if action == "delete":
                ch_name = str(channel.name)
                await channel.delete(reason=reason)
                return (
                    {"ok": True, "action": "delete", "guild_id": str(guild.id), "channel_id": str(cid), "name": ch_name},
                    False,
                )

            if action in ("pin", "unpin"):
                mid = _parse_int_id(args.get("message_id"), "message_id")
                msg = await channel.fetch_message(mid)
                if action == "pin":
                    await msg.pin(reason=reason)
                else:
                    await msg.unpin(reason=reason)
                return (
                    {"ok": True, "action": action, "guild_id": str(guild.id), "channel_id": str(channel.id), "message_id": str(mid)},
                    False,
                )

            return {"ok": False, "error": f"Unsupported channel action: {action}"}, True
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            return {"ok": False, "error": f"Channel operation failed: {exc}"}, True
