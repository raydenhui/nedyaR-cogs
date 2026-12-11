"""Discord message and component interaction listeners for Hermes Relay."""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Optional

import discord
from redbot.core import commands

from .discord_bridge import derive_thread_name
from .economy import decode_receipt_token
from .policy import evaluate_dm_message, evaluate_guild_message
from .protocol import decode_prompt_token, parse_typed_command

log = logging.getLogger("red.nedyar.hermes.listener")

_MAX_SEEN_MESSAGES = 1024


class HermesListener:
    """Listens for Discord messages and button presses and forwards them to Hermes Relay."""

    def _remember_seen_message(self, message_id: int) -> bool:
        """Return True if ``message_id`` was already seen; otherwise record it."""
        seen: OrderedDict[int, None] = getattr(self, "_seen_message_ids", None)
        if seen is None:
            seen = OrderedDict()
            self._seen_message_ids = seen
        if message_id in seen:
            return True
        seen[message_id] = None
        while len(seen) > _MAX_SEEN_MESSAGES:
            seen.popitem(last=False)
        return False

    async def _get_command_prefixes(self, guild: Optional[discord.Guild]) -> list[str]:
        """Return valid Redbot command prefixes for ``guild`` (or DMs when ``None``)."""
        fn = getattr(self.bot, "get_valid_prefixes", None)
        if not callable(fn):
            return []
        try:
            prefixes = await fn(guild)
        except Exception:
            log.debug(
                "Failed fetching command prefixes for guild %s",
                getattr(guild, "id", None),
                exc_info=True,
            )
            return []
        return [str(p) for p in (prefixes or ()) if p]

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not getattr(self.bot, "user", None):
            return
        if message.author.id == self.bot.user.id:
            return
        if getattr(message, "type", None) is discord.MessageType.thread_created:
            return
        if self._remember_seen_message(message.id):
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        if message.guild is None:
            await self._handle_dm(message)
        else:
            await self._handle_guild_message(message)

    async def _handle_dm(self, message: discord.Message) -> None:
        dm_policy = await self.get_dm_policy()
        is_owner = await self.bot.is_owner(message.author)
        opted_in = bool(await self.config.user(message.author).dm_enabled())
        mutual_roles = self.get_mutual_role_ids(message.author) if dm_policy.allowed_roles else ()
        prefixes = await self._get_command_prefixes(None) if dm_policy.ignore_command_prefix else ()

        decision = evaluate_dm_message(
            author_id=message.author.id,
            author_is_bot=bool(message.author.bot),
            mutual_role_ids=mutual_roles,
            is_owner=is_owner,
            user_opted_in=opted_in,
            bot_id=self.bot.user.id,
            content=message.content or "",
            has_attachments=bool(message.attachments),
            policy=dm_policy,
            command_prefixes=prefixes,
        )
        if not decision.admit:
            return

        if not self.relay_server.is_connected and not self.relay_server.buffered_only:
            log.debug("Dropping DM inbound: Relay gateway is disconnected")
            return

        allowed_econ, refusal, econ_policy = await self.economy_bridge.precheck_turn(
            user=message.author,
            guild=None,
            is_owner=is_owner,
            role_ids=(),
            is_command=decision.is_command,
            command_text=decision.cleaned_text,
        )
        if not allowed_econ:
            if refusal:
                await message.channel.send(refusal, allowed_mentions=discord.AllowedMentions.none())
            return

        profile = await self.resolve_profile_for_scope(user=message.author, is_owner=is_owner)
        if econ_policy is not None:
            self.economy_bridge.register_turn(
                message_id=message.id,
                user_id=message.author.id,
                guild_id=None,
                channel_id=message.channel.id,
                profile=profile,
                prompt_text=decision.cleaned_text,
                input_chars=len(decision.cleaned_text or ""),
                policy=econ_policy,
                message_obj=message,
                user_obj=message.author,
            )
        event = self.bridge.build_message_event(
            message,
            cleaned_text=decision.cleaned_text,
            is_command=decision.is_command,
            profile=profile,
        )
        await self.relay_server.push_inbound(event)

    async def _handle_guild_message(self, message: discord.Message) -> None:
        policy = await self.refresh_guild_policy(message.guild.id)
        if not policy.enabled:
            return

        channel = message.channel
        parent_id = getattr(channel, "parent_id", None)
        is_thread = isinstance(channel, discord.Thread) or parent_id is not None

        reference = getattr(message, "reference", None)
        is_reply_message = getattr(message, "type", None) is discord.MessageType.reply
        is_reply_to_bot = False
        if reference and reference.type is discord.MessageType.reply:
            resolved = reference.resolved
            if resolved is not None and getattr(resolved.author, "id", None) == self.bot.user.id:
                is_reply_to_bot = True

        role_ids = [r.id for r in getattr(message.author, "roles", ()) or ()]
        is_owner = await self.bot.is_owner(message.author)
        mention_user_ids = [u.id for u in getattr(message, "mentions", ()) or ()]
        mention_role_ids = [r.id for r in getattr(message, "role_mentions", ()) or ()]
        prefixes = await self._get_command_prefixes(message.guild) if policy.ignore_command_prefix else ()

        decision = evaluate_guild_message(
            author_id=message.author.id,
            author_is_bot=bool(message.author.bot),
            author_role_ids=role_ids,
            is_owner=is_owner,
            bot_id=self.bot.user.id,
            channel_id=channel.id,
            parent_channel_id=parent_id,
            is_thread=is_thread,
            bot_participated_in_thread=is_thread and self.bridge.is_bot_active_thread(channel.id),
            content=message.content or "",
            mention_user_ids=mention_user_ids,
            mention_role_ids=mention_role_ids,
            mention_everyone=bool(getattr(message, "mention_everyone", False)),
            is_reply_to_bot=is_reply_to_bot,
            is_reply_message=is_reply_message,
            has_attachments=bool(message.attachments),
            policy=policy,
            command_prefixes=prefixes,
        )
        if not decision.admit:
            return

        if not self.relay_server.is_connected and not self.relay_server.buffered_only:
            log.debug("Dropping guild inbound in %s: Relay gateway is disconnected", channel.id)
            return

        # Handle typed /thread directly on Discord before forwarding any prompt.
        parsed_cmd = parse_typed_command(decision.cleaned_text) if decision.is_command else None
        if parsed_cmd and parsed_cmd[0] == "thread":
            await self._handle_typed_thread_command(message, parsed_cmd[1], is_thread)
            return

        allowed_econ, refusal, econ_policy = await self.economy_bridge.precheck_turn(
            user=message.author,
            guild=message.guild,
            is_owner=is_owner,
            role_ids=role_ids,
            is_command=decision.is_command,
            command_text=decision.cleaned_text,
        )
        if not allowed_econ:
            if refusal:
                await self.economy_bridge.send_guild_refusal(
                    message=message,
                    channel=channel,
                    user=message.author,
                    refusal=refusal,
                    policy=econ_policy,
                )
            return

        effective_channel: Any = channel
        auto_thread_created = False
        auto_thread_initial_name: str | None = None

        if decision.should_auto_thread:
            initial_name = derive_thread_name(decision.cleaned_text)
            try:
                thread = await message.create_thread(name=initial_name)
                self._remember_seen_message(thread.id)
                self.bridge.register_auto_thread(str(thread.id), initial_name)
                effective_channel = thread
                auto_thread_created = True
                auto_thread_initial_name = initial_name
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.warning("Auto-thread creation failed in channel %s: %s", channel.id, exc)

        context: list[dict[str, Any]] | None = None
        context_error = False
        if decision.should_backfill and not is_thread:
            context, context_error = await self.bridge.fetch_history_backfill(
                channel,
                message,
                self.bot.user.id,
                policy.history_backfill_limit,
            )

        profile = await self.resolve_profile_for_scope(
            user=message.author,
            guild_id=message.guild.id,
            channel_id=channel.id,
            parent_channel_id=parent_id,
            is_owner=is_owner,
        )
        if econ_policy is not None:
            backfill_chars = sum(len(str(item.get("text") or "")) for item in (context or ()))
            self.economy_bridge.register_turn(
                message_id=message.id,
                user_id=message.author.id,
                guild_id=message.guild.id,
                channel_id=effective_channel.id,
                profile=profile,
                prompt_text=decision.cleaned_text,
                input_chars=len(decision.cleaned_text or "") + backfill_chars,
                policy=econ_policy,
                message_obj=message,
                user_obj=message.author,
            )
        event = self.bridge.build_message_event(
            message,
            cleaned_text=decision.cleaned_text,
            is_command=decision.is_command,
            channel_override=effective_channel,
            auto_thread_created=auto_thread_created,
            auto_thread_initial_name=auto_thread_initial_name,
            context=context,
            context_error=context_error,
            profile=profile,
        )
        await self.relay_server.push_inbound(event)

    async def _handle_typed_thread_command(
        self,
        message: discord.Message,
        args: str,
        is_thread: bool,
    ) -> None:
        if is_thread:
            await message.channel.send("You are already inside a thread.")
            return
        thread_name = derive_thread_name(args or "Hermes Thread", max_len=100)
        try:
            thread = await message.create_thread(name=thread_name)
        except (discord.Forbidden, discord.HTTPException) as exc:
            await message.channel.send(f"Could not create thread: {exc}")
            return
        self._remember_seen_message(thread.id)
        self.bridge.register_auto_thread(str(thread.id), thread_name)
        await thread.send(f"Thread **{thread_name}** started. Send a message here to chat with Hermes.")

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is not discord.InteractionType.component:
            return
        data = interaction.data or {}
        custom_id = str(data.get("custom_id") or "")
        receipt_id = decode_receipt_token(custom_id)
        if receipt_id is not None:
            await self.economy_bridge.handle_receipt_interaction(interaction, receipt_id)
            return

        decoded = decode_prompt_token(custom_id)
        if decoded is None:
            return

        allowed, reason = await self.is_interaction_authorized(interaction)
        if not allowed:
            await interaction.response.send_message(reason, ephemeral=True)
            return

        if not self.relay_server.is_connected and not self.relay_server.buffered_only:
            await interaction.response.send_message(
                "Hermes gateway is currently disconnected.",
                ephemeral=True,
            )
            return

        prompt_id, option_id = decoded
        await interaction.response.defer()
        channel = interaction.channel
        profile = await self.resolve_profile_for_scope(
            user=interaction.user,
            guild_id=getattr(interaction, "guild_id", None),
            channel_id=getattr(channel, "id", None),
            parent_channel_id=getattr(channel, "parent_id", None),
        )
        event = self.bridge.build_prompt_response_event(
            interaction, prompt_id, option_id, profile=profile
        )
        await self.relay_server.push_inbound(event)
