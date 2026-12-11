from __future__ import annotations

import asyncio
import contextlib
from typing import Optional

import aiohttp
import discord
from redbot.core import commands

from ..abc import MixinMeta
from ..api import SheetsApiError, SheetsNotConfiguredError
from ..auth import ServiceAccountCredentials, SheetsAuthError
from ..formatting import sheet_url
from ..models import extract_spreadsheet_id
from ..server_api import ServerApiError, ServerNotConfiguredError, validate_server_url
from .finance_cmds import FinanceCommands


class SetupCommands(MixinMeta):
    """Owner credential setup and per-guild configuration commands for FCFinance."""

    @FinanceCommands.fcfinance.group(name="setup")
    @commands.is_owner()
    async def fc_setup(self, ctx: commands.Context):
        """Manage global credentials and test the active guild backend."""

    @fc_setup.command(name="serviceaccount", aliases=["sa", "credentials"])
    async def fc_setup_serviceaccount(
        self, ctx: commands.Context, *, json_payload: Optional[str] = None
    ):
        """Set the Google Service Account JSON key (paste inline or attach `.json` file).

        Your message is deleted immediately if sent in a server channel.
        """
        raw: Optional[str] = json_payload
        if ctx.message.attachments and not raw:
            attachment = ctx.message.attachments[0]
            if attachment.size > 65536:
                await ctx.send("Attached file is too large for a Service Account key.")
                return
            raw_bytes = await attachment.read()
            raw = raw_bytes.decode("utf-8", errors="replace")

        if ctx.guild:
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await ctx.message.delete()

        if not raw or not raw.strip():
            await ctx.send(
                "Provide the Service Account JSON text or attach the `.json` file "
                "(recommended in DMs)."
            )
            return

        cleaned = raw.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if len(lines) >= 3:
                cleaned = "\n".join(lines[1:-1]).strip()

        try:
            creds = ServiceAccountCredentials.from_json(cleaned)
        except SheetsAuthError as exc:
            await ctx.send(f"Invalid Service Account JSON: {exc}")
            return

        await self.config.service_account_json.set(creds.to_json())
        await self.reset_client()
        await ctx.send(
            f"Google Service Account configured (`{creds.client_email}`). "
            "Share your Google Sheet as **Editor** with that email address."
        )

    @fc_setup.command(name="clearaccount")
    async def fc_setup_clearaccount(self, ctx: commands.Context):
        """Remove the stored Google Service Account credentials."""
        await self.config.service_account_json.set(None)
        await self.reset_client()
        await ctx.send("Stored Google Service Account credentials cleared.")

    @fc_setup.command(name="test")
    async def fc_setup_test(self, ctx: commands.Context):
        """Verify active backend authentication and access (Google Sheets or CompanyLedger-Server)."""
        if ctx.guild and await self.get_guild_backend(ctx.guild) == "server":
            client, server_url = await self.get_guild_server_client(ctx.guild)
            if not client or not server_url:
                await ctx.send(
                    "Server backend is selected, but no URL is set. "
                    "Run `[p]fcfinance config server <url> <api_key>`."
                )
                return
            async with ctx.typing():
                try:
                    health = await client.check_health()
                    ov, fc_name = await client.fetch_overview()
                except (ServerApiError, ServerNotConfiguredError) as exc:
                    await ctx.send(f"CompanyLedger-Server check failed: {exc}")
                    return
                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    await ctx.send(f"Network error contacting CompanyLedger-Server: {exc}")
                    return
            await ctx.send(
                f"Connected to **CompanyLedger-Server** (`{server_url}`, v{health.get('version', '?')}).\n"
                f"Free Company: **{fc_name}** · Chest Balance: **{ov.chest_balance} Gil** ({ov.metadata})"
            )
            return

        client = await self.get_client()
        if not client.is_authenticated:
            await ctx.send("No Google Service Account key is set yet.")
            return

        if not ctx.guild:
            await ctx.send(
                f"Credentials parsed cleanly for `{client.service_account_email}`. "
                "Run this inside a configured Discord server to verify sheet access."
            )
            return

        sheet_id = await self.get_guild_sheet_id(ctx.guild)
        if not sheet_id:
            await ctx.send(
                f"Service Account loaded (`{client.service_account_email}`), "
                "but this server has no sheet configured yet."
            )
            return

        async with ctx.typing():
            try:
                meta = await client.get_spreadsheet_meta(sheet_id)
            except (SheetsAuthError, SheetsApiError, SheetsNotConfiguredError) as exc:
                await ctx.send(f"Connection test failed: {exc}")
                return
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                await ctx.send(f"Network error during test: {exc}")
                return

        tabs = ", ".join(meta.get("tabs", [])[:8]) or "none"
        await ctx.send(
            f"Connected to **{meta.get('title')}** as `{client.service_account_email}`.\n"
            f"Tabs found: `{tabs}`"
        )

    @FinanceCommands.fcfinance.group(name="config")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def fc_config(self, ctx: commands.Context):
        """Configure backend (`sheets`/`server`), alert channel, and permissions for this server."""

    @fc_config.command(name="backend")
    async def fc_config_backend(self, ctx: commands.Context, mode: str = ""):
        """Select or view the active server backend (`sheets` or `server`)."""
        if not mode.strip():
            cur = await self.get_guild_backend(ctx.guild)
            await ctx.send(
                f"Active backend for this server: **{cur}**. "
                "Switch with `[p]fcfinance config backend server` or `sheets`."
            )
            return

        cleaned = mode.strip().lower()
        if cleaned not in ("sheets", "server"):
            await ctx.send("Backend must be `sheets` or `server`.")
            return

        guild_conf = self.config.guild(ctx.guild)
        await guild_conf.backend.set(cleaned)
        await guild_conf.seen_keys.set([])
        await guild_conf.poller_initialized.set(False)
        await ctx.send(f"FCFinance backend switched to **{cleaned}**.")

    @fc_config.command(name="server")
    async def fc_config_server(
        self,
        ctx: commands.Context,
        server_url: str,
        api_key: Optional[str] = None,
    ):
        """Configure CompanyLedger-Server URL and optional scoped API key (`discord_bot`).

        Your invoking message is deleted immediately if an API key is included.
        """
        if api_key and ctx.guild:
            with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                await ctx.message.delete()

        try:
            clean_url = validate_server_url(server_url)
        except ValueError as exc:
            await ctx.send(str(exc))
            return

        guild_conf = self.config.guild(ctx.guild)
        await guild_conf.server_url.set(clean_url)
        if api_key is not None and api_key.strip():
            await guild_conf.server_api_key.set(api_key.strip())
        await guild_conf.backend.set("server")
        await guild_conf.seen_keys.set([])
        await guild_conf.poller_initialized.set(False)
        await self.reset_guild_server_client(ctx.guild.id)

        key_note = "API key saved." if api_key else "Keep existing API key (or re-run with `<api_key>`)."
        await ctx.send(
            f"CompanyLedger-Server configured: <{clean_url}> (backend set to **server**). {key_note}"
        )

    @fc_config.command(name="clearserver")
    async def fc_config_clearserver(self, ctx: commands.Context):
        """Clear saved CompanyLedger-Server URL and API key for this server."""
        guild_conf = self.config.guild(ctx.guild)
        await guild_conf.server_url.set(None)
        await guild_conf.server_api_key.set(None)
        await guild_conf.backend.set("sheets")
        await self.reset_guild_server_client(ctx.guild.id)
        await ctx.send("Cleared CompanyLedger-Server settings and reverted backend to `sheets`.")

    @fc_config.command(name="sheet")
    async def fc_config_sheet(self, ctx: commands.Context, spreadsheet_id_or_url: str):
        """Set the Google Spreadsheet ID or full edit URL for this server."""
        try:
            sheet_id = extract_spreadsheet_id(spreadsheet_id_or_url)
        except ValueError as exc:
            await ctx.send(str(exc))
            return

        guild_conf = self.config.guild(ctx.guild)
        await guild_conf.spreadsheet_id.set(sheet_id)
        await guild_conf.seen_keys.set([])
        await guild_conf.poller_initialized.set(False)
        await ctx.send(f"Spreadsheet linked: <{sheet_url(sheet_id)}> (`{sheet_id}`).")

    @fc_config.command(name="form")
    async def fc_config_form(
        self, ctx: commands.Context, form_url: Optional[str] = None
    ):
        """Set or clear the Google Form URL shown by `[p]fcfinance form`."""
        guild_conf = self.config.guild(ctx.guild)
        if not form_url:
            await guild_conf.form_url.set(None)
            await ctx.send("Google Form URL cleared.")
            return
        await guild_conf.form_url.set(form_url.strip())
        await ctx.send(f"Google Form URL set to <{form_url.strip()}>.")

    @fc_config.command(name="channel")
    async def fc_config_channel(
        self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None
    ):
        """Assign or clear the channel where new Ledger transactions are announced."""
        guild_conf = self.config.guild(ctx.guild)
        if channel is None:
            await guild_conf.channel_id.set(None)
            await ctx.send("Finance notification channel cleared.")
            return
        await guild_conf.channel_id.set(channel.id)
        await ctx.send(f"Finance notifications will be posted in {channel.mention}.")

    @fc_config.command(name="poll")
    async def fc_config_poll(self, ctx: commands.Context, interval: str = ""):
        """Set background polling interval in minutes (1-60), or `off` to disable."""
        guild_conf = self.config.guild(ctx.guild)
        raw = interval.strip().lower()
        if not raw:
            current = await guild_conf.poll_interval_minutes()
            status = f"every {current} minute(s)" if current else "disabled"
            await ctx.send(
                f"Background polling is currently **{status}**. "
                "Use `[p]fcfinance config poll 5` or `[p]fcfinance config poll off`."
            )
            return

        if raw in ("off", "0", "disable", "disabled"):
            await guild_conf.poll_interval_minutes.set(0)
            await ctx.send("Background ledger polling disabled.")
            return

        if not raw.isdigit():
            await ctx.send("Pass an integer minute interval (`1`-`60`) or `off`.")
            return

        minutes = int(raw)
        if minutes < 1 or minutes > 60:
            await ctx.send("Polling interval must be between 1 and 60 minutes.")
            return

        channel_id = await guild_conf.channel_id()
        if not channel_id:
            await ctx.send(
                "Assign a notification channel first with `[p]fcfinance config channel #channel`."
            )
            return

        await guild_conf.poll_interval_minutes.set(minutes)
        seeded = await self.seed_poller_baseline(ctx.guild)
        note = (
            f" Seeded baseline with {seeded} existing ledger rows."
            if seeded is not None
            else " Baseline will seed on the first successful poll."
        )
        await ctx.send(f"Background polling enabled every **{minutes}** minute(s).{note}")

    @fc_config.command(name="logrole")
    async def fc_config_logrole(
        self, ctx: commands.Context, role: Optional[discord.Role] = None
    ):
        """Allow members with this role to run `audit` and `log` (omit to restrict to admins)."""
        guild_conf = self.config.guild(ctx.guild)
        if role is None:
            await guild_conf.log_role_id.set(None)
            await ctx.send("Only server admins or the bot owner can run `audit` / `log` now.")
            return
        await guild_conf.log_role_id.set(role.id)
        await ctx.send(f"Members with {role.mention} can now run `audit` and `log`.")

    @fc_config.command(name="view", aliases=["settings"])
    async def fc_config_view(self, ctx: commands.Context):
        """Show current FCFinance settings for this server."""
        guild_conf = self.config.guild(ctx.guild)
        backend = await self.get_guild_backend(ctx.guild)
        sheet_id = await guild_conf.spreadsheet_id()
        form_url = await guild_conf.form_url()
        server_url = await guild_conf.server_url()
        has_server_key = bool(await guild_conf.server_api_key())
        channel_id = await guild_conf.channel_id()
        poll_minutes = await guild_conf.poll_interval_minutes()
        log_role_id = await guild_conf.log_role_id()
        client = await self.get_client()

        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        role = ctx.guild.get_role(log_role_id) if log_role_id else None

        embed = discord.Embed(
            title="FCFinance Settings",
            color=await ctx.embed_colour(),
        )
        embed.add_field(name="Active Backend", value=f"`{backend}`", inline=True)
        embed.add_field(
            name="CompanyLedger-Server",
            value=f"{server_url} (API key: {'Configured' if has_server_key else 'Not set'})"
            if server_url
            else "Not set",
            inline=False,
        )
        embed.add_field(
            name="Service Account",
            value=f"`{client.service_account_email}`" if client.is_authenticated else "Not set",
            inline=False,
        )
        embed.add_field(
            name="Spreadsheet",
            value=f"[{sheet_id}]({sheet_url(sheet_id)})" if sheet_id else "Not set",
            inline=False,
        )
        embed.add_field(name="Form URL", value=form_url or "Not set", inline=False)
        embed.add_field(
            name="Alert Channel",
            value=channel.mention if channel else "Not set",
            inline=True,
        )
        embed.add_field(
            name="Poll Interval",
            value=f"{poll_minutes} min" if poll_minutes else "Off",
            inline=True,
        )
        embed.add_field(
            name="Logger Role",
            value=role.mention if role else "Admins / Owner only",
            inline=True,
        )
        await ctx.send(embed=embed)
