"""Owner-only Relay server and global DM access commands."""

from __future__ import annotations

import contextlib
from typing import Optional

import discord
from redbot.core import commands

from ..auth import generate_secret
from .guild_cmds import GuildCommands, _add_channel_id, _parse_bool_arg, _remove_channel_id


async def _send_secret_safely(ctx: commands.Context, content: str) -> bool:
    """Send sensitive Relay snippets via DM when invoked inside a guild."""
    if ctx.guild is None:
        await ctx.send(content)
        return True
    try:
        await ctx.author.send(content)
        return True
    except discord.Forbidden:
        return False


class RelayCommands:
    """Owner-only Relay configuration and DM access commands."""

    @GuildCommands.hermes_relay.command(name="host")
    async def relay_host(self, ctx: commands.Context, host: str) -> None:
        """Set the bind host for the Relay server (default ``127.0.0.1``)."""
        cleaned = host.strip()
        await self.config.relay_host.set(cleaned)
        if self.relay_server.is_listening:
            await self.restart_relay()
        await ctx.send(f"Hermes Relay bind host set to `{cleaned}`.")

    @GuildCommands.hermes_relay.command(name="port")
    async def relay_port(self, ctx: commands.Context, port: int) -> None:
        """Set the bind port for the Relay server (default ``42356``)."""
        if not 1 <= port <= 65535:
            await ctx.send("Port must be between `1` and `65535`.")
            return
        await self.config.relay_port.set(port)
        if self.relay_server.is_listening:
            await self.restart_relay()
        await ctx.send(f"Hermes Relay bind port set to `{port}`.")

    @GuildCommands.hermes_relay.command(name="gatewayid")
    async def relay_gatewayid(self, ctx: commands.Context, gateway_id: str) -> None:
        """Set the expected ``GATEWAY_RELAY_ID`` (default ``gw-redbot``)."""
        cleaned = gateway_id.strip()
        await self.config.relay_gateway_id.set(cleaned)
        self.relay_server.update_credentials(gateway_id=cleaned)
        await ctx.send(f"Hermes Relay gateway ID set to `{cleaned}`.")

    @GuildCommands.hermes_relay.command(name="secret")
    async def relay_secret(self, ctx: commands.Context, secret: Optional[str] = None) -> None:
        """Set or generate the HMAC-SHA256 Relay secret.

        Omit the argument or pass ``generate`` to mint a new 256-bit secret.
        When providing a manual secret in a server channel, the command message is deleted.
        """
        if secret is None or secret.strip().lower() == "generate":
            new_secret = generate_secret()
            await self.config.relay_secret.set(new_secret)
            if self.relay_server.is_listening:
                await self.restart_relay()
            elif await self.config.relay_autostart():
                await self.start_relay()

            env_text = await self._format_env_snippet(new_secret)
            dm_sent = await _send_secret_safely(
                ctx,
                f"Generated a new Hermes Relay secret.\nAdd this to `~/.hermes/.env`:\n```env\n{env_text}\n```",
            )
            if ctx.guild is not None:
                if dm_sent:
                    await ctx.send("Generated a new Relay secret and sent the `.env` config to your DMs.")
                else:
                    await ctx.send(
                        "Generated and saved a new Relay secret, but I could not DM you. "
                        "Enable DMs and run `[p]hermes relay env` in DM to copy it."
                    )
            return

        manual = secret.strip()
        if len(manual) < 16:
            await ctx.send("Secret must be at least 16 characters.")
            return
        with contextlib.suppress(discord.Forbidden, discord.HTTPException):
            if ctx.guild is not None:
                await ctx.message.delete()
        await self.config.relay_secret.set(manual)
        if self.relay_server.is_listening:
            await self.restart_relay()
        elif await self.config.relay_autostart():
            await self.start_relay()
        await ctx.send("Hermes Relay secret updated.")

    @GuildCommands.hermes_relay.command(name="autostart")
    async def relay_autostart(self, ctx: commands.Context, state: str) -> None:
        """Toggle whether the Relay server starts automatically on cog load (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Invalid boolean. Use `on` or `off`.")
            return
        await self.config.relay_autostart.set(parsed)
        await ctx.send(f"Hermes Relay autostart set to `{'on' if parsed else 'off'}`.")

    @GuildCommands.hermes_relay.command(name="start")
    async def relay_start(self, ctx: commands.Context) -> None:
        """Start the Relay server."""
        try:
            await self.start_relay()
        except Exception as exc:
            await ctx.send(f"Could not start Relay server: {exc}")
            return
        await ctx.send(
            f"Hermes Relay listening on `{self.relay_server.host}:{self.relay_server.bound_port}`."
        )

    @GuildCommands.hermes_relay.command(name="stop")
    async def relay_stop(self, ctx: commands.Context) -> None:
        """Stop the Relay server."""
        await self.stop_relay()
        await ctx.send("Hermes Relay server stopped.")

    @GuildCommands.hermes_relay.command(name="restart")
    async def relay_restart(self, ctx: commands.Context) -> None:
        """Restart the Relay server."""
        try:
            await self.restart_relay()
        except Exception as exc:
            await ctx.send(f"Could not restart Relay server: {exc}")
            return
        await ctx.send(
            f"Hermes Relay restarted on `{self.relay_server.host}:{self.relay_server.bound_port}`."
        )

    @GuildCommands.hermes_relay.command(name="status")
    async def relay_status(self, ctx: commands.Context) -> None:
        """Show Relay server bind, connection, buffer, and capability status."""
        host = await self.config.relay_host()
        port = await self.config.relay_port()
        gw_id = await self.config.relay_gateway_id()
        secret_set = bool(await self.config.relay_secret())
        srv = self.relay_server

        embed = discord.Embed(title="Hermes Relay Status", color=await ctx.embed_colour())
        embed.add_field(
            name="Server",
            value="Listening" if srv.is_listening else "Stopped",
            inline=True,
        )
        embed.add_field(
            name="Bind Address",
            value=f"`{host}:{srv.bound_port if srv.is_listening else port}`",
            inline=True,
        )
        embed.add_field(
            name="Gateway Connected",
            value=f"Yes (`{srv.connected_gateway_id}`)" if srv.is_connected else "No",
            inline=True,
        )
        embed.add_field(name="Expected Gateway ID", value=f"`{gw_id}`", inline=True)
        embed.add_field(name="Secret Configured", value="Yes" if secret_set else "No", inline=True)
        embed.add_field(
            name="Buffer",
            value=f"{srv.buffered_count} queued (idle={srv.buffered_only})",
            inline=True,
        )
        embed.add_field(
            name="Manifest Commands",
            value=str(len(srv.command_manifest)),
            inline=True,
        )
        embed.add_field(
            name="MCP Endpoint",
            value="Enabled (`/mcp`)" if srv.mcp_enabled else "Disabled",
            inline=True,
        )
        profile_policy = await self.refresh_profile_policy()
        routing_text = (
            f"Active ({profile_policy.rule_count} rules)"
            if profile_policy.rule_count
            else "Single profile (default)"
        )
        embed.add_field(name="Profile Routing", value=routing_text, inline=True)
        wh_count = srv.usage_webhook_count
        embed.add_field(
            name="Usage Webhooks",
            value=f"Active ({wh_count} events)" if wh_count > 0 else "None received yet",
            inline=True,
        )
        await ctx.send(embed=embed)

    @GuildCommands.hermes_relay.command(name="env")
    async def relay_env(self, ctx: commands.Context) -> None:
        """Print the ``~/.hermes/.env`` snippet (sent via DM when run in a server)."""
        secret = await self.config.relay_secret()
        if not secret:
            await ctx.send("Relay secret is not set yet. Run `[p]hermes relay secret generate` first.")
            return
        snippet = await self._format_env_snippet(secret)
        sent = await _send_secret_safely(ctx, f"```env\n{snippet}\n```")
        if ctx.guild is not None:
            if sent:
                await ctx.send("Sent the Hermes `.env` snippet to your DMs.")
            else:
                await ctx.send("Could not DM you. Run `[p]hermes relay env` directly in a DM with me.")

    async def _format_env_snippet(self, secret: str) -> str:
        port = await self.config.relay_port()
        gw_id = await self.config.relay_gateway_id()
        bot_id = str(self.bot.user.id) if getattr(self.bot, "user", None) else "<BOT_USER_ID>"
        return (
            f"GATEWAY_RELAY_URL=ws://127.0.0.1:{port}/relay\n"
            f"GATEWAY_RELAY_ID={gw_id}\n"
            f"GATEWAY_RELAY_SECRET={secret}\n"
            f"GATEWAY_RELAY_PLATFORMS=discord\n"
            f'GATEWAY_RELAY_BOT_IDS={{"discord":{{"botId":"{bot_id}"}}}}'
        )

    # ── Owner DM policy controls ─────────────────────────────────────────

    @GuildCommands.hermes_dm.command(name="policy")
    async def dm_policy(self, ctx: commands.Context, mode: str) -> None:
        """Set global DM policy (`allowlist`, `optin`, `all`, or `disabled`)."""
        lowered = mode.strip().lower()
        if lowered not in ("allowlist", "optin", "all", "disabled"):
            await ctx.send("Invalid DM policy. Choose `allowlist`, `optin`, `all`, or `disabled`.")
            return
        await self.config.dm_policy.set(lowered)
        await ctx.send(f"Global DM policy set to `{lowered}`.")

    @GuildCommands.hermes_dm.command(name="allowuser")
    async def dm_allow_user(self, ctx: commands.Context, user: discord.User) -> None:
        added = await _add_channel_id(self.config.dm_allowed_users, user.id)
        if added:
            await ctx.send(f"Added `{user}` (`{user.id}`) to DM allowlist.")
        else:
            await ctx.send(f"`{user}` is already in the DM allowlist.")

    @GuildCommands.hermes_dm.command(name="denyuser")
    async def dm_deny_user(self, ctx: commands.Context, user: discord.User) -> None:
        removed = await _remove_channel_id(self.config.dm_allowed_users, user.id)
        if removed:
            await ctx.send(f"Removed `{user}` from DM allowlist.")
        else:
            await ctx.send(f"`{user}` was not in the DM allowlist.")

    @GuildCommands.hermes_dm.command(name="allowrole")
    async def dm_allow_role(self, ctx: commands.Context, role: discord.Role) -> None:
        added = await _add_channel_id(self.config.dm_allowed_roles, role.id)
        if added:
            await ctx.send(f"Added role **{role.name}** (`{role.id}`) to DM allowlist.")
        else:
            await ctx.send(f"Role **{role.name}** is already in the DM allowlist.")

    @GuildCommands.hermes_dm.command(name="denyrole")
    async def dm_deny_role(self, ctx: commands.Context, role: discord.Role) -> None:
        removed = await _remove_channel_id(self.config.dm_allowed_roles, role.id)
        if removed:
            await ctx.send(f"Removed role **{role.name}** from DM allowlist.")
        else:
            await ctx.send(f"Role **{role.name}** was not in the DM allowlist.")

    @GuildCommands.hermes_dm.command(name="ignoreprefix")
    async def dm_ignoreprefix(self, ctx: commands.Context, state: str) -> None:
        """Ignore DM messages starting with the bot's command prefix (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Invalid boolean. Use `on` or `off`.")
            return
        await self.config.dm_ignore_command_prefix.set(parsed)
        await ctx.send(f"DM ignore command prefix set to `{'on' if parsed else 'off'}`.")

    @GuildCommands.hermes_dm.command(name="view")
    async def dm_view(self, ctx: commands.Context) -> None:
        """Show global DM access policy and allowlists."""
        policy = await self.get_dm_policy()
        users = ", ".join(f"<@{uid}>" for uid in policy.allowed_users) or "None (owners only)"
        roles = ", ".join(f"`{rid}`" for rid in policy.allowed_roles) or "None"
        embed = discord.Embed(title="Hermes Global DM Policy", color=await ctx.embed_colour())
        embed.add_field(name="Mode", value=f"`{policy.mode}`", inline=True)
        embed.add_field(
            name="Ignore Command Prefix",
            value="Yes" if policy.ignore_command_prefix else "No",
            inline=True,
        )
        profile_policy = await self.refresh_profile_policy()
        owner_prof = (
            f"`{profile_policy.dm_owner_profile}`"
            if profile_policy.dm_owner_profile
            else "`default` (unpinned)"
        )
        default_prof = (
            f"`{profile_policy.dm_default_profile}`"
            if profile_policy.dm_default_profile
            else "`default` (unpinned)"
        )
        embed.add_field(name="Owner DM Profile", value=owner_prof, inline=True)
        embed.add_field(name="Default DM Profile", value=default_prof, inline=True)
        if profile_policy.dm_user_profiles:
            embed.add_field(
                name="Per-User DM Overrides",
                value=f"{len(profile_policy.dm_user_profiles)} configured (see `[p]hermes profile view`)",
                inline=False,
            )
        embed.add_field(name="Allowed Users", value=users, inline=False)
        embed.add_field(name="Allowed Role IDs", value=roles, inline=False)
        await ctx.send(embed=embed)
