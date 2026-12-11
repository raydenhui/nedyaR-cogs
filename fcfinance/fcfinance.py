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
from .api import GoogleSheetsClient
from .commands import FCFinanceCommands
from .embeds import to_discord_embed
from .formatting import build_new_transaction_embed
from .poller import diff_new_entries
from .server_api import CompanyLedgerServerClient

log = logging.getLogger("red.nedyar.fcfinance")

DEFAULT_GLOBAL = {
    "service_account_json": None,
}

DEFAULT_GUILD = {
    "backend": "sheets",
    "spreadsheet_id": None,
    "form_url": None,
    "server_url": None,
    "server_api_key": None,
    "channel_id": None,
    "poll_interval_minutes": 0,
    "log_role_id": None,
    "poller_initialized": False,
    "seen_keys": [],
}


class FCFinance(
    FCFinanceCommands,
    commands.Cog,
    metaclass=CompositeMetaClass,
):
    """FFXIV Free Company treasury tracker for Google Sheets or CompanyLedger-Server."""

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(
            self, identifier=9428175304, force_registration=True
        )
        self.config.register_global(**DEFAULT_GLOBAL)
        self.config.register_guild(**DEFAULT_GUILD)
        self._client: Optional[GoogleSheetsClient] = None
        self._server_clients: dict[int, tuple[str, str, CompanyLedgerServerClient]] = {}
        self._last_poll_at: dict[int, float] = {}

    async def cog_load(self) -> None:
        if not self._poll_loop.is_running():
            self._poll_loop.start()

    async def cog_unload(self) -> None:
        if self._poll_loop.is_running():
            self._poll_loop.cancel()
        if self._client:
            await self._client.close()
            self._client = None
        for _, _, client in list(self._server_clients.values()):
            await client.close()
        self._server_clients.clear()

    async def get_client(self) -> GoogleSheetsClient:
        if self._client is None:
            creds_json = await self.config.service_account_json()
            self._client = GoogleSheetsClient(creds_json)
        return self._client

    async def reset_client(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None

    async def get_guild_sheet_id(self, guild: Optional[discord.Guild]) -> Optional[str]:
        if guild is None:
            return None
        return await self.config.guild(guild).spreadsheet_id()

    async def get_guild_backend(self, guild: Optional[discord.Guild]) -> str:
        if guild is None:
            return "sheets"
        val = await self.config.guild(guild).backend()
        return val if val in ("sheets", "server") else "sheets"

    async def get_guild_server_client(
        self, guild: Optional[discord.Guild]
    ) -> tuple[Optional[CompanyLedgerServerClient], Optional[str]]:
        if guild is None:
            return None, None
        conf = self.config.guild(guild)
        url = await conf.server_url()
        key = await conf.server_api_key()
        if not url:
            return None, None

        cached = self._server_clients.get(guild.id)
        if cached and cached[0] == url and cached[1] == (key or ""):
            return cached[2], url
        if cached:
            await cached[2].close()
        client = CompanyLedgerServerClient(url, key)
        self._server_clients[guild.id] = (url, key or "", client)
        return client, url

    async def reset_guild_server_client(self, guild_id: int) -> None:
        cached = self._server_clients.pop(guild_id, None)
        if cached:
            await cached[2].close()

    async def can_log_finance(self, ctx: commands.Context) -> bool:
        if await self.bot.is_owner(ctx.author):
            return True
        if ctx.guild is None:
            return False
        member = ctx.author
        if isinstance(member, discord.Member):
            if member.guild_permissions.administrator or member.guild_permissions.manage_guild:
                return True
            log_role_id = await self.config.guild(ctx.guild).log_role_id()
            if log_role_id and any(r.id == log_role_id for r in member.roles):
                return True
        return False

    async def seed_poller_baseline(self, guild: discord.Guild) -> Optional[int]:
        backend = await self.get_guild_backend(guild)
        entries = None
        if backend == "server":
            client, _ = await self.get_guild_server_client(guild)
            if not client or not client.is_configured:
                return None
            try:
                entries = await client.fetch_ledger()
            except Exception as exc:
                log.warning("Could not seed server ledger baseline for guild %s: %s", guild.id, exc)
                return None
        else:
            sheet_id = await self.get_guild_sheet_id(guild)
            client = await self.get_client()
            if not sheet_id or not client.is_authenticated:
                return None
            try:
                entries = await client.fetch_ledger(sheet_id)
            except Exception as exc:
                log.warning("Could not seed ledger baseline for guild %s: %s", guild.id, exc)
                return None

        _, seen_keys = diff_new_entries(entries, [], initialized=False)
        guild_conf = self.config.guild(guild)
        await guild_conf.seen_keys.set(seen_keys)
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

            backend = data.get("backend") or "sheets"
            if backend == "server":
                if not data.get("server_url") or not data.get("server_api_key"):
                    continue
            else:
                if not data.get("spreadsheet_id"):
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
                await self._poll_single_guild(guild, channel, backend, data)

    async def _poll_single_guild(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        backend: str,
        data: dict,
    ) -> None:
        sheet_id = data.get("spreadsheet_id") or ""
        dashboard_url: Optional[str] = None

        if backend == "server":
            client, server_url = await self.get_guild_server_client(guild)
            if not client or not client.is_configured:
                return
            dashboard_url = server_url
            try:
                entries = await client.fetch_ledger()
            except Exception as exc:
                log.warning("Server ledger poll failed for guild %s: %s", guild.id, exc)
                return
        else:
            sheets_client = await self.get_client()
            if not sheets_client.is_authenticated or not sheet_id:
                return
            try:
                entries = await sheets_client.fetch_ledger(sheet_id)
            except Exception as exc:
                log.warning("Ledger poll failed for guild %s: %s", guild.id, exc)
                return

        guild_conf = self.config.guild(guild)
        seen_keys = await guild_conf.seen_keys()
        initialized = await guild_conf.poller_initialized()

        new_entries, updated_keys = diff_new_entries(
            entries, seen_keys, initialized=initialized
        )
        await guild_conf.seen_keys.set(updated_keys)
        if not initialized:
            await guild_conf.poller_initialized.set(True)
            return

        for entry in new_entries:
            spec = build_new_transaction_embed(
                entry, sheet_id, dashboard_url=dashboard_url
            )
            try:
                await channel.send(embed=to_discord_embed(spec))
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.warning(
                    "Could not send finance notification in guild %s: %s",
                    guild.id,
                    exc,
                )
                break
