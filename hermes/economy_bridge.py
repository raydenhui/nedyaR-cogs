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
    TokenUsage,
    TrackedTurn,
    TurnUsageCorrelator,
    calculate_usage_cost,
    estimate_tokens_from_chars,
    format_charge_notice,
    is_billable_command,
    is_user_exempt,
    required_balance_for_turn,
)

log = logging.getLogger("red.nedyar.hermes.economy")

_FALLBACK_DELAY_NO_WEBHOOKS_S = 3.0
_FALLBACK_DELAY_WITH_WEBHOOKS_S = 8.0
_EXACT_IDLE_SAFETY_DELAY_S = 15.0
_POST_LLM_FALLBACK_DELAY_S = 0.5
_TURN_PRUNE_AGE_S = 300.0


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
    ) -> None:
        self.bot = bot
        self.config = config
        self._get_guild_economy_policy = get_guild_economy_policy
        self._get_dm_economy_policy = get_dm_economy_policy
        self._get_webhook_event_count = get_webhook_event_count
        self._bank = bank_module if bank_module is not None else bank

        self.correlator = TurnUsageCorrelator()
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
            refusal = (
                f"Insufficient balance to talk to Hermes. "
                f"You need at least **{required:,} {currency}** "
                f"(current balance: **{balance:,} {currency}**)."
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
        """Record an outbound Discord delivery from ``DiscordBridge`` and schedule fallback billing."""
        turn = self.correlator.record_outbound(chat_id, op, content, metadata, result)
        if turn is None or turn.settled:
            return

        mode = turn.policy.usage_mode
        if mode == "estimate_only":
            self._schedule_settle(turn.local_turn_id, _FALLBACK_DELAY_NO_WEBHOOKS_S)
            return
        if mode == "auto":
            if turn.received_exact_usage:
                delay = _EXACT_IDLE_SAFETY_DELAY_S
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

        if action == "usage_recorded":
            self._schedule_settle(turn.local_turn_id, _EXACT_IDLE_SAFETY_DELAY_S)
        elif action == "settle_now":
            if turn.received_exact_usage:
                self._cancel_timer(turn.local_turn_id)
                self._schedule_settle(turn.local_turn_id, 0.0)
            elif turn.policy.usage_mode != "webhook_only":
                self._schedule_settle(turn.local_turn_id, _POST_LLM_FALLBACK_DELAY_S)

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
