from __future__ import annotations

import asyncio
import contextlib
from typing import Optional

import aiohttp
import discord
from redbot.core import commands

from ..abc import MixinMeta
from ..server_api import ServerApiError, ServerNotConfiguredError, validate_server_url
from .finance_cmds import FinanceCommands


class SetupCommands(MixinMeta):
    """Setup and per-guild configuration commands for FCFinance."""

    @FinanceCommands.fcfinance.group(name="setup")
    async def fc_setup(self, ctx: commands.Context):
        """Test the CompanyLedger-Server connection for this server."""

    @fc_setup.command(name="test")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def fc_setup_test(self, ctx: commands.Context):
        """Verify CompanyLedger-Server connectivity and API key access."""
        client, server_url = await self.get_guild_server_client(ctx.guild)
        if not client or not server_url:
            await ctx.send(
                "No CompanyLedger-Server URL is set yet. "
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

    @FinanceCommands.fcfinance.group(name="config")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def fc_config(self, ctx: commands.Context):
        """Configure CompanyLedger-Server URL, alert channel, and permissions for this server."""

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
        await guild_conf.seen_keys.set([])
        await guild_conf.poller_initialized.set(False)
        await self.reset_guild_server_client(ctx.guild.id)

        key_note = "API key saved." if api_key else "Keep existing API key (or re-run with `<api_key>`)."
        await ctx.send(
            f"CompanyLedger-Server configured: <{clean_url}>. {key_note}"
        )

    @fc_config.command(name="clearserver")
    async def fc_config_clearserver(self, ctx: commands.Context):
        """Clear saved CompanyLedger-Server URL and API key for this server."""
        guild_conf = self.config.guild(ctx.guild)
        await guild_conf.server_url.set(None)
        await guild_conf.server_api_key.set(None)
        await guild_conf.fc_id.set("")
        await self.reset_guild_server_client(ctx.guild.id)
        await ctx.send("Cleared CompanyLedger-Server settings.")

    @fc_config.command(name="fc")
    async def fc_config_fc(self, ctx: commands.Context, fc_id_or_slug: str = ""):
        """Set or list the Free Company workspace (ID or slug) for this Discord server.

        Pass `clear`, `none`, or `default` to revert to the server default workspace.
        """
        guild_conf = self.config.guild(ctx.guild)
        raw = fc_id_or_slug.strip()
        if not raw:
            current = str((await guild_conf.fc_id()) or "").strip() or "(default)"
            lines = [f"Active FC workspace: **{current}**"]
            client, _ = await self.get_guild_server_client(ctx.guild)
            if client and client.is_configured:
                with contextlib.suppress(ServerApiError, ServerNotConfiguredError, aiohttp.ClientError, asyncio.TimeoutError):
                    fcs = await client.fetch_fcs()
                    if fcs:
                        lines.append("Available workspaces:")
                        for fc in fcs:
                            fc_id = fc.get("id", "?")
                            slug = fc.get("slug") or ""
                            name = fc.get("fc_name") or "Free Company"
                            world = fc.get("world") or ""
                            preset = fc.get("preset") or ""
                            tag = f"`{slug}`" if slug else f"`{fc_id}`"
                            meta = " · ".join(p for p in (world, preset) if p)
                            suffix = f" ({meta})" if meta else ""
                            lines.append(f"- {tag} (id `{fc_id}`): **{name}**{suffix}")
            lines.append("Use `[p]fcfinance config fc <id_or_slug>` or `[p]fcfinance config fc default`.")
            await ctx.send("\n".join(lines))
            return

        if raw.lower() in ("clear", "none", "default"):
            await guild_conf.fc_id.set("")
            await guild_conf.seen_keys.set([])
            await guild_conf.poller_initialized.set(False)
            await self.reset_guild_server_client(ctx.guild.id)
            await ctx.send("FC workspace reset to server default.")
            return

        await guild_conf.fc_id.set(raw)
        await guild_conf.seen_keys.set([])
        await guild_conf.poller_initialized.set(False)
        await self.reset_guild_server_client(ctx.guild.id)
        await ctx.send(f"FC workspace set to **`{raw}`**. Poller baseline will refresh on next poll.")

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
        server_url = await guild_conf.server_url()
        has_server_key = bool(await guild_conf.server_api_key())
        fc_id = str((await guild_conf.fc_id()) or "").strip()
        channel_id = await guild_conf.channel_id()
        poll_minutes = await guild_conf.poll_interval_minutes()
        log_role_id = await guild_conf.log_role_id()

        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        role = ctx.guild.get_role(log_role_id) if log_role_id else None

        embed = discord.Embed(
            title="FCFinance Settings",
            color=await ctx.embed_colour(),
        )
        embed.add_field(
            name="CompanyLedger-Server",
            value=f"{server_url} (API key: {'Configured' if has_server_key else 'Not set'})"
            if server_url
            else "Not set",
            inline=False,
        )
        embed.add_field(
            name="FC Workspace",
            value=fc_id or "Default",
            inline=True,
        )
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
