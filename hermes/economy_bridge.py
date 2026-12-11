"""Redbot Bank (Economy) bridge for metering and billing Hermes Agent turns."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Callable, Iterable, Optional

import discord
from redbot.core import bank

from .economy import (
    EconomyPolicy,
    EconomyReceipt,
    ReceiptStore,
    TokenUsage,
    TrackedTurn,
    TurnUsageCorrelator,
    calculate_usage_cost,
    encode_receipt_token,
    estimate_tokens_from_chars,
    format_charge_notice,
    format_insufficient_balance_notice,
    is_billable_command,
    is_private_notify_mode,
    is_user_exempt,
    required_balance_for_turn,
)

log = logging.getLogger("red.nedyar.hermes.economy")

_FALLBACK_DELAY_NO_WEBHOOKS_S = 3.0
_FALLBACK_DELAY_WITH_WEBHOOKS_S = 8.0
_IN_FLIGHT_ESTIMATE_SAFETY_DELAY_S = 180.0
_EXACT_IDLE_SAFETY_DELAY_S = 600.0
_POST_LLM_DELIVERY_GRACE_S = 2.5
_POST_LLM_CHUNK_GRACE_S = 1.0
_POST_COMPLETE_WEBHOOK_GRACE_S = 3.0
_POST_LLM_FALLBACK_DELAY_S = 0.5
_TURN_PRUNE_AGE_S = 1800.0


class EconomyBridge:
    """Coordinates Redbot Bank balance checks, usage correlation, and credit charges."""

    def __init__(
        self,
        *,
        bot: Any,
        config: Any,
        get_guild_economy_policy: Callable[[int], EconomyPolicy],
        get_dm_economy_policy: Callable[[], EconomyPolicy],
        get_webhook_event_count: Callable[[], int],
        bank_module: Any = None,
        post_llm_grace_seconds: float = _POST_LLM_DELIVERY_GRACE_S,
    ) -> None:
        self.bot = bot
        self.config = config
        self._get_guild_economy_policy = get_guild_economy_policy
        self._get_dm_economy_policy = get_dm_economy_policy
        self._get_webhook_event_count = get_webhook_event_count
        self._bank = bank_module if bank_module is not None else bank
        self._post_llm_grace_seconds = max(0.0, float(post_llm_grace_seconds))

        self.correlator = TurnUsageCorrelator()
        self.receipt_store = ReceiptStore()
        self._account_locks: dict[tuple[Optional[int], int], asyncio.Lock] = {}
        self._settle_tasks: dict[str, asyncio.Task[Any]] = {}
        self._turn_messages: dict[str, Any] = {}
        self._turn_users: dict[str, Any] = {}

    async def close(self) -> None:
        """Cancel any pending turn settlement timers."""
        for task in list(self._settle_tasks.values()):
            task.cancel()
        if self._settle_tasks:
            await asyncio.gather(*self._settle_tasks.values(), return_exceptions=True)
        self._settle_tasks.clear()
        self._turn_messages.clear()
        self._turn_users.clear()
        self.receipt_store.clear()

    async def _safe_is_global_bank(self) -> bool:
        try:
            return bool(await self._bank.is_global())
        except Exception:
            log.debug("Failed checking bank.is_global()", exc_info=True)
            return False

    async def _safe_currency_name(self, guild: Optional[Any]) -> str:
        try:
            return str(await self._bank.get_currency_name(guild) or "credits")
        except Exception:
            return "credits"

    def _account_lock(self, guild_id: Optional[int], user_id: int) -> asyncio.Lock:
        key = (guild_id, int(user_id))
        lock = self._account_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[key] = lock
        return lock

    async def precheck_turn(
        self,
        *,
        user: Any,
        guild: Optional[Any],
        is_owner: bool,
        role_ids: Iterable[int],
        is_command: bool,
        command_text: str,
    ) -> tuple[bool, Optional[str], Optional[EconomyPolicy]]:
        """Check whether ``user`` may start a Hermes turn under current Economy settings.

        Returns ``(allowed, refusal_message, active_billable_policy)``.
        When ``active_billable_policy`` is ``None``, the turn is free/exempt and does not need
        usage tracking.
        """
        if guild is not None:
            policy = self._get_guild_economy_policy(guild.id)
        else:
            policy = self._get_dm_economy_policy()

        if not policy.enabled:
            return True, None, None

        is_global = await self._safe_is_global_bank()
        if guild is None and not is_global:
            log.debug("Skipping DM economy billing because Red Bank is per-server (not global)")
            return True, None, None

        if is_user_exempt(user.id, role_ids, is_owner=is_owner, policy=policy):
            return True, None, None

        if is_command and not is_billable_command(
            command_text,
            charge_free_commands=policy.charge_free_commands,
        ):
            return True, None, None

        required = required_balance_for_turn(policy)
        if required <= 0:
            return True, None, policy

        target = user
        if guild is not None and getattr(target, "guild", None) is None and not is_global:
            member = guild.get_member(user.id) if hasattr(guild, "get_member") else None
            if member is not None:
                target = member

        try:
            balance = int(await self._bank.get_balance(target))
        except Exception as exc:
            log.warning("Failed checking Redbot bank balance for user %s: %s", getattr(user, "id", "?"), exc)
            return True, None, policy

        if balance < required:
            currency = await self._safe_currency_name(guild)
            refusal = format_insufficient_balance_notice(
                required=required,
                currency=currency,
                balance=balance,
            )
            return False, refusal, policy

        return True, None, policy

    def register_turn(
        self,
        *,
        message_id: Any,
        user_id: int,
        guild_id: Optional[int],
        channel_id: int,
        profile: Optional[str],
        prompt_text: str,
        input_chars: int,
        policy: EconomyPolicy,
        message_obj: Any = None,
        user_obj: Any = None,
    ) -> TrackedTurn:
        """Register an admitted billable Discord turn for webhook/Relay correlation."""
        pruned = self.correlator.prune_expired(max_age_seconds=_TURN_PRUNE_AGE_S)
        for stale in pruned:
            self._cancel_timer(stale.local_turn_id)
            self._turn_messages.pop(stale.local_turn_id, None)
            self._turn_users.pop(stale.local_turn_id, None)

        turn = self.correlator.register_turn(
            message_id=str(message_id),
            user_id=str(user_id),
            guild_id=guild_id,
            channel_id=str(channel_id),
            profile=profile,
            prompt_text=prompt_text,
            input_chars=input_chars,
            policy=policy,
        )
        if message_obj is not None:
            self._turn_messages[turn.local_turn_id] = message_obj
        if user_obj is not None:
            self._turn_users[turn.local_turn_id] = user_obj
        return turn

    def _cancel_timer(self, local_turn_id: str) -> None:
        task = self._settle_tasks.pop(local_turn_id, None)
        if task is not None:
            with contextlib.suppress(RuntimeError):
                if task is asyncio.current_task():
                    return
            task.cancel()

    def _schedule_settle(self, local_turn_id: str, delay_seconds: float) -> None:
        self._cancel_timer(local_turn_id)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _runner() -> None:
            try:
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                await self.settle_turn(local_turn_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Failed settling turn %s", local_turn_id)
            finally:
                current = asyncio.current_task()
                if self._settle_tasks.get(local_turn_id) is current:
                    self._settle_tasks.pop(local_turn_id, None)

        self._settle_tasks[local_turn_id] = loop.create_task(_runner())

    def on_outbound_sent(
        self,
        chat_id: str,
        op: str,
        content: str,
        metadata: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        """Record an outbound Discord delivery or lifecycle frame and update settlement timers."""
        turn = self.correlator.record_outbound(chat_id, op, content, metadata, result)
        if turn is None or turn.settled:
            return

        mode = turn.policy.usage_mode

        if op == "react":
            if turn.relay_completed:
                if turn.post_llm_received:
                    if turn.received_exact_usage or mode != "webhook_only":
                        self._schedule_settle(turn.local_turn_id, 0.0)
                elif turn.webhook_correlated or turn.received_exact_usage:
                    self._schedule_settle(turn.local_turn_id, _POST_COMPLETE_WEBHOOK_GRACE_S)
                elif mode == "estimate_only" or (mode == "auto" and self._get_webhook_event_count() == 0):
                    self._schedule_settle(turn.local_turn_id, _POST_LLM_FALLBACK_DELAY_S)
                elif mode == "auto":
                    self._schedule_settle(turn.local_turn_id, _POST_COMPLETE_WEBHOOK_GRACE_S)
            elif turn.processing_started and (turn.webhook_correlated or turn.received_exact_usage):
                self._schedule_settle(turn.local_turn_id, _EXACT_IDLE_SAFETY_DELAY_S)
            return

        if op == "typing":
            if (
                not turn.post_llm_received
                and not turn.relay_completed
                and turn.local_turn_id in self._settle_tasks
            ):
                if turn.webhook_correlated or turn.received_exact_usage:
                    self._schedule_settle(turn.local_turn_id, _EXACT_IDLE_SAFETY_DELAY_S)
                elif mode != "webhook_only":
                    self._schedule_settle(turn.local_turn_id, _IN_FLIGHT_ESTIMATE_SAFETY_DELAY_S)
            return

        if op not in ("send", "edit", "send_media"):
            return

        if turn.post_llm_received:
            if turn.received_exact_usage or mode != "webhook_only":
                self._schedule_settle(
                    turn.local_turn_id,
                    min(_POST_LLM_CHUNK_GRACE_S, self._post_llm_grace_seconds),
                )
            return

        if turn.webhook_correlated or turn.received_exact_usage:
            self._schedule_settle(turn.local_turn_id, _EXACT_IDLE_SAFETY_DELAY_S)
            return

        in_flight = turn.processing_started and not turn.relay_completed
        if mode == "estimate_only":
            delay = _IN_FLIGHT_ESTIMATE_SAFETY_DELAY_S if in_flight else _FALLBACK_DELAY_NO_WEBHOOKS_S
            self._schedule_settle(turn.local_turn_id, delay)
            return

        if mode == "auto":
            if in_flight:
                delay = _IN_FLIGHT_ESTIMATE_SAFETY_DELAY_S
            elif self._get_webhook_event_count() > 0:
                delay = _FALLBACK_DELAY_WITH_WEBHOOKS_S
            else:
                delay = _FALLBACK_DELAY_NO_WEBHOOKS_S
            self._schedule_settle(turn.local_turn_id, delay)

    async def handle_usage_webhook(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Process one Hermes outbound webhook payload from ``POST /relay/usage``."""
        action, turn = self.correlator.ingest_webhook(payload)
        if turn is None:
            return {"ok": True, "action": action}

        if action in ("correlated", "usage_recorded"):
            self._schedule_settle(turn.local_turn_id, _EXACT_IDLE_SAFETY_DELAY_S)
        elif action == "settle_now":
            if turn.received_exact_usage:
                delay = 0.0 if (turn.relay_completed or not turn.processing_started) else self._post_llm_grace_seconds
                self._schedule_settle(turn.local_turn_id, delay)
            elif turn.policy.usage_mode != "webhook_only":
                delay = (
                    _POST_LLM_FALLBACK_DELAY_S
                    if (turn.relay_completed or not turn.processing_started)
                    else self._post_llm_grace_seconds
                )
                self._schedule_settle(turn.local_turn_id, delay)

        return {"ok": True, "action": action, "turn_id": turn.local_turn_id}

    async def _resolve_account_target(self, turn: TrackedTurn, user_id: int, is_global: bool) -> Any:
        cached_user = self._turn_users.get(turn.local_turn_id)
        if turn.guild_id is not None:
            guild = self.bot.get_guild(turn.guild_id)
            if guild is not None and hasattr(guild, "get_member"):
                member = guild.get_member(user_id)
                if member is not None:
                    return member
                fetch_member = getattr(guild, "fetch_member", None)
                if callable(fetch_member):
                    with contextlib.suppress(Exception):
                        return await fetch_member(user_id)
            if not is_global:
                return cached_user if getattr(cached_user, "guild", None) is not None else None

        user = self.bot.get_user(user_id) if hasattr(self.bot, "get_user") else None
        if user is not None:
            return user
        fetch_user = getattr(self.bot, "fetch_user", None)
        if callable(fetch_user):
            with contextlib.suppress(Exception):
                return await fetch_user(user_id)
        return cached_user

    async def _record_usage_stats(
        self,
        turn: TrackedTurn,
        usage: TokenUsage,
        charged: int,
    ) -> None:
        uid = int(turn.user_id)
        now_ts = int(time.time())
        try:
            if turn.guild_id is not None:
                gconf = self.config.guild_from_id(turn.guild_id)
                await gconf.economy_total_turns.set(int(await gconf.economy_total_turns() or 0) + 1)
                await gconf.economy_total_credits.set(int(await gconf.economy_total_credits() or 0) + charged)
                await gconf.economy_total_input_tokens.set(
                    int(await gconf.economy_total_input_tokens() or 0) + usage.input_tokens
                )
                await gconf.economy_total_output_tokens.set(
                    int(await gconf.economy_total_output_tokens() or 0) + usage.output_tokens
                )
                await gconf.economy_total_cache_read_tokens.set(
                    int(await gconf.economy_total_cache_read_tokens() or 0) + usage.cache_read_tokens
                )
                await gconf.economy_total_api_calls.set(
                    int(await gconf.economy_total_api_calls() or 0) + usage.api_calls
                )

                mconf = self.config.member_from_ids(turn.guild_id, uid)
                await mconf.turns.set(int(await mconf.turns() or 0) + 1)
                await mconf.credits_spent.set(int(await mconf.credits_spent() or 0) + charged)
                await mconf.input_tokens.set(int(await mconf.input_tokens() or 0) + usage.input_tokens)
                await mconf.output_tokens.set(int(await mconf.output_tokens() or 0) + usage.output_tokens)
                await mconf.cache_read_tokens.set(
                    int(await mconf.cache_read_tokens() or 0) + usage.cache_read_tokens
                )
                await mconf.api_calls.set(int(await mconf.api_calls() or 0) + usage.api_calls)
                await mconf.last_charged_at.set(now_ts)
            else:
                uconf = self.config.user_from_id(uid)
                await uconf.dm_turns.set(int(await uconf.dm_turns() or 0) + 1)
                await uconf.dm_credits_spent.set(int(await uconf.dm_credits_spent() or 0) + charged)
                await uconf.dm_input_tokens.set(int(await uconf.dm_input_tokens() or 0) + usage.input_tokens)
                await uconf.dm_output_tokens.set(int(await uconf.dm_output_tokens() or 0) + usage.output_tokens)
                await uconf.dm_cache_read_tokens.set(
                    int(await uconf.dm_cache_read_tokens() or 0) + usage.cache_read_tokens
                )
                await uconf.dm_api_calls.set(int(await uconf.dm_api_calls() or 0) + usage.api_calls)
                await uconf.dm_last_charged_at.set(now_ts)
        except Exception:
            log.debug("Failed persisting economy usage stats for turn %s", turn.local_turn_id, exc_info=True)

    async def _resolve_notify_channel(self, turn: TrackedTurn, target: Any) -> Any:
        try:
            cid = int(turn.channel_id)
        except (TypeError, ValueError):
            cid = 0
        if cid:
            channel = self.bot.get_channel(cid) if hasattr(self.bot, "get_channel") else None
            if channel is not None:
                return channel
            fetch_channel = getattr(self.bot, "fetch_channel", None)
            if callable(fetch_channel):
                with contextlib.suppress(Exception):
                    return await fetch_channel(cid)
        if turn.guild_id is None and target is not None and callable(getattr(target, "create_dm", None)):
            with contextlib.suppress(Exception):
                return await target.create_dm()
        return None

    async def _send_dm(self, target: Any, content: str) -> bool:
        if target is None:
            return False
        try:
            send_fn = getattr(target, "send", None)
            if callable(send_fn):
                await send_fn(content, allowed_mentions=discord.AllowedMentions.none())
                return True
            create_dm = getattr(target, "create_dm", None)
            if callable(create_dm):
                dm = await create_dm()
                await dm.send(content, allowed_mentions=discord.AllowedMentions.none())
                return True
        except (discord.Forbidden, discord.HTTPException):
            return False
        return False

    def _format_context(
        self,
        *,
        guild: Any = None,
        channel: Any = None,
        msg_obj: Any = None,
    ) -> tuple[str, str]:
        guild_name = str(getattr(guild, "name", "") or "").strip()
        chan_name = str(getattr(channel, "name", "") or "").strip()
        if guild_name and chan_name:
            context_label = f"#{chan_name} ({guild_name})"
        elif chan_name:
            context_label = f"#{chan_name}"
        else:
            context_label = guild_name
        jump_url = str(getattr(msg_obj, "jump_url", "") or "").strip()
        return context_label, jump_url

    async def send_guild_refusal(
        self,
        *,
        message: Any,
        channel: Any,
        user: Any,
        refusal: str,
        policy: Optional[EconomyPolicy],
    ) -> None:
        """Deliver an insufficient-balance warning respecting private notify modes."""
        public_refusal = refusal
        if policy is not None and is_private_notify_mode(policy.notify_mode):
            guild = getattr(message, "guild", None)
            context_label, jump_url = self._format_context(
                guild=guild,
                channel=channel,
                msg_obj=message,
            )
            dm_text = refusal
            if context_label and jump_url:
                dm_text = f"{refusal}\n-# {context_label} \u2022 [Jump to message]({jump_url})"
            elif context_label:
                dm_text = f"{refusal}\n-# {context_label}"
            elif jump_url:
                dm_text = f"{refusal}\n-# [Jump to message]({jump_url})"

            if await self._send_dm(user, dm_text):
                return

            required = required_balance_for_turn(policy)
            currency = await self._safe_currency_name(guild)
            public_refusal = format_insufficient_balance_notice(
                required=required,
                currency=currency,
                balance=None,
            )

        try:
            await message.reply(
                public_refusal,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await channel.send(public_refusal, allowed_mentions=discord.AllowedMentions.none())

    async def handle_receipt_interaction(self, interaction: Any, receipt_id: str) -> None:
        """Respond ephemerally to a ``he1:<receipt_id>`` receipt button click."""
        receipt = self.receipt_store.get(receipt_id)
        if receipt is None:
            await interaction.response.send_message(
                "This receipt has expired or is no longer available. "
                "Use `[p]hermes economy usage` to check your totals and balance.",
                ephemeral=True,
            )
            return
        if int(interaction.user.id) != receipt.user_id:
            await interaction.response.send_message(
                "Only the user who was charged can view this receipt.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(receipt.notice_text, ephemeral=True)

    async def _send_notification(
        self,
        *,
        turn: TrackedTurn,
        target: Any,
        msg_obj: Any,
        usage: TokenUsage,
        charged: int,
        expected: int,
        balance: int,
        currency: str,
    ) -> None:
        if charged <= 0 and not (expected > 0 and balance == 0):
            return
        mode = turn.policy.notify_mode
        if mode == "off":
            return

        if mode == "reaction":
            if msg_obj is not None and callable(getattr(msg_obj, "add_reaction", None)):
                with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                    await msg_obj.add_reaction("\U0001fa99")
            return

        if mode == "dm":
            if turn.guild_id is None:
                channel = await self._resolve_notify_channel(turn, target)
                notice = format_charge_notice(
                    charged=charged,
                    expected=expected,
                    balance=balance,
                    currency=currency,
                    usage=usage,
                    subtext=True,
                )
                if channel is not None:
                    with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                        await channel.send(notice, allowed_mentions=discord.AllowedMentions.none())
                else:
                    await self._send_dm(target, notice)
                return

            guild = (
                self.bot.get_guild(turn.guild_id)
                if hasattr(self.bot, "get_guild")
                else getattr(msg_obj, "guild", None)
            )
            channel = await self._resolve_notify_channel(turn, target)
            context_label, context_url = self._format_context(
                guild=guild,
                channel=channel,
                msg_obj=msg_obj,
            )
            notice = format_charge_notice(
                charged=charged,
                expected=expected,
                balance=balance,
                currency=currency,
                usage=usage,
                subtext=False,
                context_label=context_label,
                context_url=context_url,
            )
            if await self._send_dm(target, notice):
                return
            if msg_obj is not None and callable(getattr(msg_obj, "add_reaction", None)):
                with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                    await msg_obj.add_reaction("\U0001fa99")
            return

        if mode == "button":
            if turn.guild_id is None:
                channel = await self._resolve_notify_channel(turn, target)
                notice = format_charge_notice(
                    charged=charged,
                    expected=expected,
                    balance=balance,
                    currency=currency,
                    usage=usage,
                    subtext=True,
                )
                if channel is not None:
                    with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                        await channel.send(notice, allowed_mentions=discord.AllowedMentions.none())
                else:
                    await self._send_dm(target, notice)
                return

            channel = await self._resolve_notify_channel(turn, target)
            if channel is None:
                return
            private_notice = format_charge_notice(
                charged=charged,
                expected=expected,
                balance=balance,
                currency=currency,
                usage=usage,
                subtext=False,
            )
            cid = int(turn.channel_id) if str(turn.channel_id).isdigit() else 0
            self.receipt_store.put(
                EconomyReceipt(
                    receipt_id=turn.local_turn_id,
                    user_id=int(turn.user_id),
                    guild_id=turn.guild_id,
                    channel_id=cid,
                    notice_text=private_notice,
                    created_at=time.monotonic(),
                )
            )
            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    label="View receipt",
                    emoji="\U0001fa99",
                    custom_id=encode_receipt_token(turn.local_turn_id),
                    style=discord.ButtonStyle.secondary,
                )
            )
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await channel.send(
                    f"-# \U0001fa99 Private receipt for <@{turn.user_id}>",
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return

        if mode == "reply":
            channel = await self._resolve_notify_channel(turn, target)
            if channel is None:
                return
            notice = format_charge_notice(
                charged=charged,
                expected=expected,
                balance=balance,
                currency=currency,
                usage=usage,
            )
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await channel.send(notice, allowed_mentions=discord.AllowedMentions.none())

    async def settle_turn(self, local_turn_id: str) -> Optional[dict[str, Any]]:
        """Idempotently compute cost, withdraw credits, record stats, and notify user."""
        turn = self.correlator.get_turn(local_turn_id)
        self._cancel_timer(local_turn_id)
        if turn is None or turn.settled:
            return None

        self.correlator.mark_settled(local_turn_id)
        msg_obj = self._turn_messages.pop(local_turn_id, None)

        try:
            usage: Optional[TokenUsage] = None
            if turn.received_exact_usage and turn.policy.usage_mode != "estimate_only":
                usage = turn.exact_usage()
            elif turn.policy.usage_mode != "webhook_only" and (
                turn.output_chars > 0 or bool(turn.sent_message_lengths) or turn.policy.base_cost > 0
            ):
                in_tok = estimate_tokens_from_chars(turn.input_chars, turn.policy.chars_per_token)
                out_tok = estimate_tokens_from_chars(turn.output_chars, turn.policy.chars_per_token)
                usage = TokenUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    api_calls=1 if (in_tok or out_tok) else 0,
                    source="estimate",
                )

            if usage is None:
                return None

            calc = calculate_usage_cost(usage, turn.policy)
            uid = int(turn.user_id)
            async with self._account_lock(turn.guild_id, uid):
                is_global = await self._safe_is_global_bank()
                target = await self._resolve_account_target(turn, uid, is_global)
                if target is None:
                    log.debug("Skipping charge: unable to resolve account target for user %s", uid)
                    return None

                if turn.guild_id is None and not is_global:
                    log.debug("Skipping DM charge because Red Bank is not global")
                    return None

                balance = int(await self._bank.get_balance(target))
                expected = calc.credits
                charged = min(expected, max(0, balance))
                new_balance = balance
                if charged > 0:
                    new_balance = int(await self._bank.withdraw_credits(target, charged))

                currency = await self._safe_currency_name(getattr(target, "guild", None))
                await self._record_usage_stats(turn, usage, charged)
        finally:
            self._turn_users.pop(local_turn_id, None)

        await self._send_notification(
            turn=turn,
            target=target,
            msg_obj=msg_obj,
            usage=usage,
            charged=charged,
            expected=expected,
            balance=new_balance,
            currency=currency,
        )
        return {
            "local_turn_id": local_turn_id,
            "charged": charged,
            "expected": expected,
            "balance": new_balance,
            "currency": currency,
            "source": usage.source,
            "usage": usage,
        }
