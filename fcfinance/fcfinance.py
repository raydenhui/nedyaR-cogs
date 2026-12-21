from __future__ import annotations

import contextlib
import logging
import time
from typing import Optional

import discord
from discord.ext import tasks
from redbot.core import Config, commands
from redbot.core.bot import Red

from .abc import CompositeMetaClass
from .commands import FCFinanceCommands
from .commands.slash_cmds import SubmissionReviewView
from .embeds import to_discord_embed
from .formatting import (
    build_new_transaction_embed,
    build_pending_submission_alert_embed,
    build_submarine_return_alert_embed,
)
from .models import (
    EXPENSE_CATEGORIES,
    INCOME_CATEGORIES,
    DiscordProfileBinding,
)
from .poller import (
    diff_new_entries,
    diff_new_submissions,
    diff_returning_submarine_batches,
)
from .server_api import CompanyLedgerServerClient

log = logging.getLogger("red.nedyar.fcfinance")
PROFILE_CACHE_TTL = 30.0
CATEGORIES_CACHE_TTL = 60.0

DEFAULT_GUILD = {
    "server_url": None,
    "server_api_key": None,
    "fc_id": "",
    "channel_id": None,
    "poll_interval_minutes": 0,
    "log_role_id": None,
    "poller_initialized": False,
    "seen_keys": [],
    "seen_sub_alerts": [],
    "seen_submission_ids": [],
}


class FCFinance(
    FCFinanceCommands,
    commands.Cog,
    metaclass=CompositeMetaClass,
):
    """FFXIV Free Company treasury tracker for CompanyLedger-Server."""

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(
            self, identifier=9428175304, force_registration=True
        )
        self.config.register_guild(**DEFAULT_GUILD)
        self._server_clients: dict[
            int, tuple[str, str, str, CompanyLedgerServerClient]
        ] = {}
        self._profile_cache: dict[
            tuple[int, int], tuple[float, Optional[DiscordProfileBinding]]
        ] = {}
        self._categories_cache: dict[
            int, tuple[float, tuple[tuple[str, ...], tuple[str, ...]]]
        ] = {}
        self._last_poll_at: dict[int, float] = {}

    async def cog_load(self) -> None:
        if not self._poll_loop.is_running():
            self._poll_loop.start()

    async def cog_unload(self) -> None:
        if self._poll_loop.is_running():
            self._poll_loop.cancel()
        for _, _, _, client in list(self._server_clients.values()):
            await client.close()
        self._server_clients.clear()
        self._profile_cache.clear()
        self._categories_cache.clear()

    async def get_guild_server_client(
        self, guild: Optional[discord.Guild]
    ) -> tuple[Optional[CompanyLedgerServerClient], Optional[str]]:
        if guild is None:
            return None, None
        conf = self.config.guild(guild)
        url = await conf.server_url()
        key = await conf.server_api_key()
        fc_id = str((await conf.fc_id()) or "").strip()
        if not url:
            return None, None

        cached = self._server_clients.get(guild.id)
        if cached and cached[0] == url and cached[1] == (key or "") and cached[2] == fc_id:
            return cached[3], url
        if cached:
            await cached[3].close()
        client = CompanyLedgerServerClient(url, key, fc_id=fc_id or None)
        self._server_clients[guild.id] = (url, key or "", fc_id, client)
        return client, url

    async def reset_guild_server_client(self, guild_id: int) -> None:
        cached = self._server_clients.pop(guild_id, None)
        if cached:
            await cached[3].close()
        for key in [k for k in self._profile_cache if k[0] == guild_id]:
            self._profile_cache.pop(key, None)
        self._categories_cache.pop(guild_id, None)

    async def get_guild_categories(
        self, guild: Optional[discord.Guild]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        fallback = (INCOME_CATEGORIES, EXPENSE_CATEGORIES)
        if guild is None:
            return fallback
        now = time.monotonic()
        cached = self._categories_cache.get(guild.id)
        if cached and (now - cached[0]) < CATEGORIES_CACHE_TTL:
            return cached[1]
        client, _ = await self.get_guild_server_client(guild)
        if not client or not client.is_configured:
            return fallback
        try:
            inc, exp = await client.fetch_categories()
        except Exception as exc:
            log.debug("Category lookup failed for guild %s: %s", guild.id, exc)
            return fallback
        result = (
            tuple(inc) if inc else INCOME_CATEGORIES,
            tuple(exp) if exp else EXPENSE_CATEGORIES,
        )
        self._categories_cache[guild.id] = (now, result)
        return result

    def invalidate_bound_profile(self, guild_id: int, user_id: int) -> None:
        self._profile_cache.pop((int(guild_id), int(user_id)), None)

    async def get_bound_profile(
        self,
        guild: Optional[discord.Guild],
        user,
        *,
        force_refresh: bool = False,
    ) -> Optional[DiscordProfileBinding]:
        if guild is None or user is None:
            return None
        user_id = getattr(user, "id", None)
        if not user_id:
            return None

        cache_key = (int(guild.id), int(user_id))
        now = time.monotonic()
        if not force_refresh and cache_key in self._profile_cache:
            cached_at, cached_prof = self._profile_cache[cache_key]
            if (now - cached_at) < PROFILE_CACHE_TTL:
                return cached_prof

        client, _ = await self.get_guild_server_client(guild)
        if not client or not client.is_configured:
            return None
        try:
            profile = await client.fetch_discord_profile(str(user_id))
        except Exception as exc:
            log.debug(
                "Bound profile lookup failed for guild %s user %s: %s",
                guild.id,
                user_id,
                exc,
            )
            return None

        self._profile_cache[cache_key] = (now, profile)
        return profile

    async def resolve_actor_name(
        self, guild: Optional[discord.Guild], user
    ) -> str:
        fallback = (
            getattr(user, "display_name", None)
            or getattr(user, "name", None)
            or "Discord User"
        )
        profile = await self.get_bound_profile(guild, user)
        if profile and profile.bound:
            bound_name = profile.character_name.strip() or profile.username.strip()
            if bound_name:
                return bound_name
        return str(fallback)

    async def can_log_member(self, guild: Optional[discord.Guild], user) -> bool:
        if user is None:
            return False
        if await self.bot.is_owner(user):
            return True
        if guild is None:
            return False
        if isinstance(user, discord.Member):
            if user.guild_permissions.administrator or user.guild_permissions.manage_guild:
                return True
            log_role_id = await self.config.guild(guild).log_role_id()
            if log_role_id and any(r.id == log_role_id for r in user.roles):
                return True
        profile = await self.get_bound_profile(guild, user)
        if (
            profile
            and profile.bound
            and profile.is_active
            and profile.role.lower() in ("admin", "officer")
        ):
            return True
        return False

    async def can_log_finance(self, ctx: commands.Context) -> bool:
        return await self.can_log_member(ctx.guild, ctx.author)

    async def seed_poller_baseline(self, guild: discord.Guild) -> Optional[int]:
        client, _ = await self.get_guild_server_client(guild)
        if not client or not client.is_configured:
            return None
        try:
            entries = await client.fetch_ledger()
        except Exception as exc:
            log.warning("Could not seed server ledger baseline for guild %s: %s", guild.id, exc)
            return None

        _, seen_keys = diff_new_entries(entries, [], initialized=False)
        now_unix = int(time.time())
        seen_subs: list[str] = []
        seen_subms: list[int] = []
        with contextlib.suppress(Exception):
            fleet = await client.fetch_submarines()
            _, seen_subs = diff_returning_submarine_batches(fleet.slots, now_unix, [], initialized=False)
        with contextlib.suppress(Exception):
            subms = await client.fetch_submissions("pending")
            _, seen_subms = diff_new_submissions(subms, [], initialized=False)

        guild_conf = self.config.guild(guild)
        await guild_conf.seen_keys.set(seen_keys)
        await guild_conf.seen_sub_alerts.set(seen_subs)
        await guild_conf.seen_submission_ids.set(seen_subms)
        await guild_conf.poller_initialized.set(True)
        self._last_poll_at[guild.id] = time.monotonic()
        return len(seen_keys)

    @tasks.loop(minutes=1)
    async def _poll_loop(self) -> None:
        await self._poll_all_guilds()

    @_poll_loop.before_loop
    async def _before_poll_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def _poll_all_guilds(self) -> None:
        all_guilds = await self.config.all_guilds()
        now = time.monotonic()

        for guild_id, data in all_guilds.items():
            interval_min = int(data.get("poll_interval_minutes") or 0)
            channel_id = data.get("channel_id")
            if interval_min <= 0 or not channel_id:
                continue

            if not data.get("server_url") or not data.get("server_api_key"):
                continue

            last = self._last_poll_at.get(guild_id, 0.0)
            if (now - last) < (interval_min * 60):
                continue

            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue

            self._last_poll_at[guild_id] = now
            with contextlib.suppress(Exception):
                await self._poll_single_guild(guild, channel)

    async def _poll_single_guild(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
    ) -> None:
        client, server_url = await self.get_guild_server_client(guild)
        if not client or not client.is_configured:
            return
        try:
            entries = await client.fetch_ledger()
        except Exception as exc:
            log.warning("Server ledger poll failed for guild %s: %s", guild.id, exc)
            return

        guild_conf = self.config.guild(guild)
        seen_keys = await guild_conf.seen_keys()
        seen_sub_alerts = await guild_conf.seen_sub_alerts()
        seen_subm_ids = await guild_conf.seen_submission_ids()
        initialized = await guild_conf.poller_initialized()
        now_unix = int(time.time())

        new_entries, updated_keys = diff_new_entries(
            entries, seen_keys, initialized=initialized
        )
        await guild_conf.seen_keys.set(updated_keys)

        returning_batches = []
        new_subms = []
        with contextlib.suppress(Exception):
            fleet = await client.fetch_submarines()
            returning_batches, updated_sub_keys = diff_returning_submarine_batches(
                fleet.slots, now_unix, seen_sub_alerts, initialized=initialized
            )
            await guild_conf.seen_sub_alerts.set(updated_sub_keys)

        with contextlib.suppress(Exception):
            subms = await client.fetch_submissions("pending")
            new_subms, updated_subm_ids = diff_new_submissions(
                subms, seen_subm_ids, initialized=initialized
            )
            await guild_conf.seen_submission_ids.set(updated_subm_ids)

        if not initialized:
            await guild_conf.poller_initialized.set(True)
            return

        for entry in new_entries:
            spec = build_new_transaction_embed(entry, dashboard_url=server_url)
            try:
                await channel.send(embed=to_discord_embed(spec))
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.warning(
                    "Could not send finance notification in guild %s: %s",
                    guild.id,
                    exc,
                )
                break

        for batch in returning_batches:
            spec = build_submarine_return_alert_embed(batch, dashboard_url=server_url)
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await channel.send(embed=to_discord_embed(spec))

        for subm in new_subms:
            spec = build_pending_submission_alert_embed(subm, dashboard_url=server_url)
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await channel.send(
                    embed=to_discord_embed(spec),
                    view=SubmissionReviewView(self, [subm]),
                )
