"""Owner-only MCP policy and cog-control management commands."""

from __future__ import annotations

from typing import Optional

import discord
from redbot.core import commands

from ..mcp_policy import HARD_BLOCKED_COMMANDS, VALID_COMMAND_MODES, MCPPolicy, normalize_command_name
from .guild_cmds import GuildCommands, _parse_bool_arg


async def _add_norm(conf_attr, value: str) -> bool:
    items = [normalize_command_name(x) for x in (await conf_attr() or []) if normalize_command_name(x)]
    if value in items:
        return False
    items.append(value)
    await conf_attr.set(items)
    return True


async def _remove_norm(conf_attr, value: str) -> bool:
    items = [normalize_command_name(x) for x in (await conf_attr() or []) if normalize_command_name(x)]
    if value not in items:
        return False
    items.remove(value)
    await conf_attr.set(items)
    return True


def _format_list(items: tuple[str, ...]) -> str:
    return ", ".join(f"`{x}`" for x in items) if items else "None"


class MCPCommands:
    """Owner commands under ``[p]hermes mcp`` governing Redbot MCP access."""

    @staticmethod
    def _resolve_loaded_cog_name(bot, target: str) -> Optional[str]:
        norm = normalize_command_name(target)
        for name in (getattr(bot, "cogs", {}) or {}):
            if normalize_command_name(name) == norm:
                return name
        return None

    def _scope_target(self, ctx: commands.Context) -> tuple[object, Optional[int], str]:
        if ctx.guild is not None:
            return self.config.guild(ctx.guild), ctx.guild.id, f"server **{ctx.guild.name}**"
        return self.config, None, "global (DM / default)"

    async def _refresh_scope_policy(self, guild_id: Optional[int]) -> MCPPolicy:
        if guild_id is not None:
            return await self.refresh_guild_mcp_policy(guild_id)
        return await self.refresh_mcp_policy()

    @GuildCommands.hermes_mcp.command(name="view")
    async def mcp_view(self, ctx: commands.Context) -> None:
        """Show current Redbot MCP policy for this server (or global DM settings in DM)."""
        global_policy = await self.refresh_mcp_policy()
        host = await self.config.relay_host()
        port = await self.config.relay_port()

        if ctx.guild is not None:
            policy = await self.refresh_guild_mcp_policy(ctx.guild.id)
            embed = discord.Embed(
                title=f"Hermes Redbot MCP Policy — {ctx.guild.name}",
                color=await ctx.embed_colour(),
            )
            embed.add_field(
                name="Global /mcp Endpoint",
                value="Enabled" if global_policy.enabled else "Disabled",
                inline=True,
            )
            embed.add_field(
                name="Server MCP Enabled",
                value="Yes" if policy.enabled else "No",
                inline=True,
            )
        else:
            policy = global_policy
            embed = discord.Embed(
                title="Hermes Redbot MCP Policy (Global / DM)",
                color=await ctx.embed_colour(),
            )
            embed.add_field(
                name="Enabled",
                value="Yes" if policy.enabled else "No",
                inline=True,
            )
            embed.add_field(name="Endpoint", value=f"`http://{host}:{port}/mcp`", inline=True)

        actors = (
            ", ".join(f"<@{uid}>" for uid in policy.allowed_actors)
            if policy.allowed_actors
            else "Owners only"
        )
        embed.add_field(name="Command Mode", value=f"`{policy.command_mode}`", inline=True)
        embed.add_field(name="Allowed Cogs", value=_format_list(policy.allowed_cogs), inline=False)
        embed.add_field(name="Denied Cogs", value=_format_list(policy.denied_cogs), inline=False)
        embed.add_field(name="Allowed Commands", value=_format_list(policy.allowed_commands), inline=False)
        embed.add_field(name="Denied Commands", value=_format_list(policy.denied_commands), inline=False)
        embed.add_field(
            name="Discord Writes",
            value="Enabled" if policy.allow_discord_writes else "Disabled",
            inline=True,
        )
        embed.add_field(
            name="Default Deliver to Channel",
            value="Yes" if policy.default_deliver_to_channel else "No (silent capture)",
            inline=True,
        )
        embed.add_field(name="Command Timeout", value=f"{policy.command_timeout:.0f}s", inline=True)
        embed.add_field(name="Allowed Actors", value=actors, inline=False)

        if ctx.guild is None:
            enabled_lines = []
            for guild in sorted(getattr(self.bot, "guilds", ()) or (), key=lambda g: g.name.lower()):
                g_policy = await self.refresh_guild_mcp_policy(guild.id)
                if g_policy.enabled:
                    writes = "on" if g_policy.allow_discord_writes else "off"
                    enabled_lines.append(
                        f"**{guild.name}** (`{guild.id}`): mode=`{g_policy.command_mode}`, writes=`{writes}`"
                    )
            servers_text = "\n".join(enabled_lines) if enabled_lines else "None (all servers fail-closed by default)"
            if len(servers_text) > 1000:
                servers_text = servers_text[:997] + "..."
            embed.add_field(name="Servers with MCP Enabled", value=servers_text, inline=False)
        else:
            embed.add_field(name="Endpoint", value=f"`http://{host}:{port}/mcp`", inline=True)

        await ctx.send(embed=embed)

    @GuildCommands.hermes_mcp.command(name="toggle")
    async def mcp_toggle(self, ctx: commands.Context) -> None:
        """Enable or disable MCP for this server (or the global endpoint when run in DM)."""
        conf, guild_id, label = self._scope_target(ctx)
        current = bool(await conf.mcp_enabled())
        new_val = not current
        await conf.mcp_enabled.set(new_val)
        await self._refresh_scope_policy(guild_id)
        state = "enabled" if new_val else "disabled"
        note = ""
        if guild_id is not None and new_val and not self.get_mcp_policy().enabled:
            note = " Note: the global `/mcp` endpoint is currently disabled (`[p]hermes mcp endpoint on`)."
        await ctx.send(f"Hermes Redbot MCP **{state}** for {label}.{note}")

    @GuildCommands.hermes_mcp.command(name="endpoint")
    async def mcp_endpoint(self, ctx: commands.Context, state: str) -> None:
        """Enable or disable the global ``/mcp`` HTTP endpoint across all scopes (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Please pass `on` or `off`.")
            return
        await self.config.mcp_enabled.set(parsed)
        await self.refresh_mcp_policy()
        label = "enabled" if parsed else "disabled"
        await ctx.send(f"Global Hermes Redbot `/mcp` HTTP endpoint **{label}**.")

    @GuildCommands.hermes_mcp.command(name="mode")
    async def mcp_mode(self, ctx: commands.Context, mode: str) -> None:
        """Set cog command execution mode for this scope: ``disabled``, ``allowlist``, or ``all_safe``."""
        cleaned = mode.strip().lower()
        if cleaned not in VALID_COMMAND_MODES:
            await ctx.send("Mode must be `disabled`, `allowlist`, or `all_safe`.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await conf.mcp_command_mode.set(cleaned)
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"MCP command execution mode set to `{cleaned}` for {label}.")

    @GuildCommands.hermes_mcp.command(name="allowcog")
    async def mcp_allowcog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Allow MCP to run commands belonging to ``cog_name`` for this scope (case-insensitive)."""
        norm = normalize_command_name(cog_name)
        if not norm:
            await ctx.send("Cog name cannot be empty.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await _remove_norm(conf.mcp_denied_cogs, norm)
        added = await _add_norm(conf.mcp_allowed_cogs, norm)
        await self._refresh_scope_policy(guild_id)
        loaded = self._resolve_loaded_cog_name(self.bot, norm)
        note = f" (loaded cog `{loaded}`)" if loaded else " (not currently loaded; saved anyway)"
        verb = "Added" if added else "Already allowed:"
        await ctx.send(f"{verb} cog `{norm}`{note} for {label}.")

    @GuildCommands.hermes_mcp.command(name="denycog")
    async def mcp_denycog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Deny MCP from running commands belonging to ``cog_name`` for this scope."""
        norm = normalize_command_name(cog_name)
        if not norm:
            await ctx.send("Cog name cannot be empty.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await _remove_norm(conf.mcp_allowed_cogs, norm)
        await _add_norm(conf.mcp_denied_cogs, norm)
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"Denied cog `{norm}` for MCP execution in {label}.")

    @GuildCommands.hermes_mcp.command(name="removecog")
    async def mcp_removecog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Remove ``cog_name`` from both MCP cog allow and deny lists for this scope."""
        norm = normalize_command_name(cog_name)
        conf, guild_id, label = self._scope_target(ctx)
        removed_a = await _remove_norm(conf.mcp_allowed_cogs, norm)
        removed_d = await _remove_norm(conf.mcp_denied_cogs, norm)
        await self._refresh_scope_policy(guild_id)
        if removed_a or removed_d:
            await ctx.send(f"Removed `{norm}` from MCP cog lists for {label}.")
        else:
            await ctx.send(f"Cog `{norm}` was not in MCP cog lists for {label}.")

    @GuildCommands.hermes_mcp.command(name="allowcmd")
    async def mcp_allowcmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Allow MCP to run ``command_name`` (and its subcommands) for this scope."""
        norm = normalize_command_name(command_name)
        if not norm:
            await ctx.send("Command name cannot be empty.")
            return
        for blocked in HARD_BLOCKED_COMMANDS:
            if norm == blocked or norm.startswith(blocked + " "):
                await ctx.send(f"`{norm}` is hard-blocked by MCP safety policy and cannot be enabled.")
                return
        conf, guild_id, label = self._scope_target(ctx)
        await _remove_norm(conf.mcp_denied_commands, norm)
        added = await _add_norm(conf.mcp_allowed_commands, norm)
        await self._refresh_scope_policy(guild_id)
        msg = (
            f"Allowed command `{norm}` for MCP execution in {label}."
            if added
            else f"`{norm}` is already allowed in {label}."
        )
        await ctx.send(msg)

    @GuildCommands.hermes_mcp.command(name="denycmd")
    async def mcp_denycmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Deny MCP from running ``command_name`` (and its subcommands) for this scope."""
        norm = normalize_command_name(command_name)
        if not norm:
            await ctx.send("Command name cannot be empty.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await _remove_norm(conf.mcp_allowed_commands, norm)
        await _add_norm(conf.mcp_denied_commands, norm)
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"Denied command `{norm}` for MCP execution in {label}.")

    @GuildCommands.hermes_mcp.command(name="removecmd")
    async def mcp_removecmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Remove ``command_name`` from both MCP command allow and deny lists for this scope."""
        norm = normalize_command_name(command_name)
        conf, guild_id, label = self._scope_target(ctx)
        removed_a = await _remove_norm(conf.mcp_allowed_commands, norm)
        removed_d = await _remove_norm(conf.mcp_denied_commands, norm)
        await self._refresh_scope_policy(guild_id)
        if removed_a or removed_d:
            await ctx.send(f"Removed `{norm}` from MCP command lists for {label}.")
        else:
            await ctx.send(f"Command `{norm}` was not in MCP command lists for {label}.")

    @GuildCommands.hermes_mcp.command(name="discordwrites")
    async def mcp_discordwrites(self, ctx: commands.Context, state: str) -> None:
        """Toggle direct Discord write tools (send, roles, channels) for this scope (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Please pass `on` or `off`.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await conf.mcp_allow_discord_writes.set(parsed)
        await self._refresh_scope_policy(guild_id)
        state_lbl = "enabled" if parsed else "disabled"
        await ctx.send(f"MCP direct Discord write tools **{state_lbl}** for {label}.")

    @GuildCommands.hermes_mcp.command(name="deliver")
    async def mcp_deliver(self, ctx: commands.Context, state: str) -> None:
        """Toggle whether MCP-invoked cog commands post into Discord channels (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Please pass `on` or `off`.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await conf.mcp_default_deliver_to_channel.set(parsed)
        await self._refresh_scope_policy(guild_id)
        mode = "deliver to channel" if parsed else "silent capture only"
        await ctx.send(f"MCP default command output mode set to **{mode}** for {label}.")

    @GuildCommands.hermes_mcp.command(name="allowactor")
    async def mcp_allowactor(self, ctx: commands.Context, user: discord.User) -> None:
        """Allow a non-owner Discord user ID as invoker in ``redbot_run_command`` for this scope."""
        conf, guild_id, label = self._scope_target(ctx)
        items = list(await conf.mcp_allowed_actors() or [])
        if user.id in items:
            await ctx.send(f"{user.mention} is already an allowed MCP actor for {label}.")
            return
        items.append(user.id)
        await conf.mcp_allowed_actors.set(items)
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"Added {user.mention} (`{user.id}`) to allowed MCP actors for {label}.")

    @GuildCommands.hermes_mcp.command(name="denyactor")
    async def mcp_denyactor(self, ctx: commands.Context, user: discord.User) -> None:
        """Remove a user ID from extra MCP actors for this scope."""
        conf, guild_id, label = self._scope_target(ctx)
        items = list(await conf.mcp_allowed_actors() or [])
        if user.id not in items:
            await ctx.send(f"{user.mention} was not in allowed MCP actors for {label}.")
            return
        items.remove(user.id)
        await conf.mcp_allowed_actors.set(items)
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"Removed {user.mention} (`{user.id}`) from allowed MCP actors for {label}.")

    @GuildCommands.hermes_mcp.command(name="timeout")
    async def mcp_timeout(self, ctx: commands.Context, seconds: float) -> None:
        """Set MCP cog command execution timeout in seconds (`1`-`60`) for this scope."""
        if not 1 <= seconds <= 60:
            await ctx.send("Timeout must be between `1` and `60` seconds.")
            return
        conf, guild_id, label = self._scope_target(ctx)
        await conf.mcp_command_timeout.set(float(seconds))
        await self._refresh_scope_policy(guild_id)
        await ctx.send(f"MCP command timeout set to `{seconds:.1f}s` for {label}.")

    @GuildCommands.hermes_mcp.command(name="config")
    async def mcp_config_snippet(self, ctx: commands.Context) -> None:
        """Print the ``~/.hermes/config.yaml`` snippet for connecting Hermes to Redbot MCP."""
        port = int(await self.config.relay_port())
        yaml_snippet = (
            "mcp_servers:\n"
            "  redbot:\n"
            f'    url: "http://127.0.0.1:{port}/mcp"\n'
            "    headers:\n"
            '      Authorization: "Bearer ${GATEWAY_RELAY_SECRET}"\n'
            "    timeout: 120"
        )
        await ctx.send(
            "Add this to `~/.hermes/config.yaml` (or set `${REDBOT_MCP_SECRET}` in a secondary "
            "profile's `.env` and `config.yaml`):\n"
            f"```yaml\n{yaml_snippet}\n```"
        )
