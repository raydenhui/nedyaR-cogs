"""Owner-only MCP policy and cog-control management commands."""

from __future__ import annotations

from typing import Optional

import discord
from redbot.core import commands

from ..mcp_policy import HARD_BLOCKED_COMMANDS, VALID_COMMAND_MODES, normalize_command_name
from .guild_cmds import _parse_bool_arg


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
    def _guild_cmds():
        from .guild_cmds import GuildCommands

        return GuildCommands

    @staticmethod
    def _resolve_loaded_cog_name(bot, target: str) -> Optional[str]:
        norm = normalize_command_name(target)
        for name in (getattr(bot, "cogs", {}) or {}):
            if normalize_command_name(name) == norm:
                return name
        return None


def _attach_mcp_commands() -> None:
    from .guild_cmds import GuildCommands

    mcp_group = GuildCommands.hermes_mcp

    @mcp_group.command(name="view")
    async def mcp_view(self, ctx: commands.Context) -> None:
        """Show current Redbot MCP server and cog-control policy."""
        policy = await self.refresh_mcp_policy()
        host = await self.config.relay_host()
        port = await self.config.relay_port()
        actors = ", ".join(f"<@{uid}>" for uid in policy.allowed_actors) if policy.allowed_actors else "Owners only"

        embed = discord.Embed(title="Hermes Redbot MCP Policy", color=await ctx.embed_colour())
        embed.add_field(name="Enabled", value="Yes" if policy.enabled else "No", inline=True)
        embed.add_field(name="Endpoint", value=f"`http://{host}:{port}/mcp`", inline=True)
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
        await ctx.send(embed=embed)

    @mcp_group.command(name="toggle")
    async def mcp_toggle(self, ctx: commands.Context) -> None:
        """Enable or disable the embedded `/mcp` HTTP endpoint."""
        current = bool(await self.config.mcp_enabled())
        new_val = not current
        await self.config.mcp_enabled.set(new_val)
        await self.refresh_mcp_policy()
        state = "enabled" if new_val else "disabled"
        await ctx.send(f"Hermes Redbot MCP endpoint **{state}**.")

    @mcp_group.command(name="mode")
    async def mcp_mode(self, ctx: commands.Context, mode: str) -> None:
        """Set cog command execution mode: ``disabled``, ``allowlist``, or ``all_safe``."""
        cleaned = mode.strip().lower()
        if cleaned not in VALID_COMMAND_MODES:
            await ctx.send("Mode must be `disabled`, `allowlist`, or `all_safe`.")
            return
        await self.config.mcp_command_mode.set(cleaned)
        await self.refresh_mcp_policy()
        await ctx.send(f"MCP command execution mode set to `{cleaned}`.")

    @mcp_group.command(name="allowcog")
    async def mcp_allowcog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Allow MCP to run commands belonging to ``cog_name`` (case-insensitive)."""
        norm = normalize_command_name(cog_name)
        if not norm:
            await ctx.send("Cog name cannot be empty.")
            return
        await _remove_norm(self.config.mcp_denied_cogs, norm)
        added = await _add_norm(self.config.mcp_allowed_cogs, norm)
        await self.refresh_mcp_policy()
        loaded = MCPCommands._resolve_loaded_cog_name(self.bot, norm)
        note = f" (loaded cog `{loaded}`)" if loaded else " (not currently loaded; saved anyway)"
        verb = "Added" if added else "Already allowed:"
        await ctx.send(f"{verb} cog `{norm}`{note}.")

    @mcp_group.command(name="denycog")
    async def mcp_denycog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Deny MCP from running commands belonging to ``cog_name``."""
        norm = normalize_command_name(cog_name)
        if not norm:
            await ctx.send("Cog name cannot be empty.")
            return
        await _remove_norm(self.config.mcp_allowed_cogs, norm)
        await _add_norm(self.config.mcp_denied_cogs, norm)
        await self.refresh_mcp_policy()
        await ctx.send(f"Denied cog `{norm}` for MCP execution.")

    @mcp_group.command(name="removecog")
    async def mcp_removecog(self, ctx: commands.Context, *, cog_name: str) -> None:
        """Remove ``cog_name`` from both MCP cog allow and deny lists."""
        norm = normalize_command_name(cog_name)
        removed_a = await _remove_norm(self.config.mcp_allowed_cogs, norm)
        removed_d = await _remove_norm(self.config.mcp_denied_cogs, norm)
        await self.refresh_mcp_policy()
        if removed_a or removed_d:
            await ctx.send(f"Removed `{norm}` from MCP cog lists.")
        else:
            await ctx.send(f"Cog `{norm}` was not in MCP cog lists.")

    @mcp_group.command(name="allowcmd")
    async def mcp_allowcmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Allow MCP to run ``command_name`` (and its subcommands)."""
        norm = normalize_command_name(command_name)
        if not norm:
            await ctx.send("Command name cannot be empty.")
            return
        for blocked in HARD_BLOCKED_COMMANDS:
            if norm == blocked or norm.startswith(blocked + " "):
                await ctx.send(f"`{norm}` is hard-blocked by MCP safety policy and cannot be enabled.")
                return
        await _remove_norm(self.config.mcp_denied_commands, norm)
        added = await _add_norm(self.config.mcp_allowed_commands, norm)
        await self.refresh_mcp_policy()
        msg = f"Allowed command `{norm}` for MCP execution." if added else f"`{norm}` is already allowed."
        await ctx.send(msg)

    @mcp_group.command(name="denycmd")
    async def mcp_denycmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Deny MCP from running ``command_name`` (and its subcommands)."""
        norm = normalize_command_name(command_name)
        if not norm:
            await ctx.send("Command name cannot be empty.")
            return
        await _remove_norm(self.config.mcp_allowed_commands, norm)
        await _add_norm(self.config.mcp_denied_commands, norm)
        await self.refresh_mcp_policy()
        await ctx.send(f"Denied command `{norm}` for MCP execution.")

    @mcp_group.command(name="removecmd")
    async def mcp_removecmd(self, ctx: commands.Context, *, command_name: str) -> None:
        """Remove ``command_name`` from both MCP command allow and deny lists."""
        norm = normalize_command_name(command_name)
        removed_a = await _remove_norm(self.config.mcp_allowed_commands, norm)
        removed_d = await _remove_norm(self.config.mcp_denied_commands, norm)
        await self.refresh_mcp_policy()
        if removed_a or removed_d:
            await ctx.send(f"Removed `{norm}` from MCP command lists.")
        else:
            await ctx.send(f"Command `{norm}` was not in MCP command lists.")

    @mcp_group.command(name="discordwrites")
    async def mcp_discordwrites(self, ctx: commands.Context, state: str) -> None:
        """Enable or disable direct Discord write tools (send, roles, channels) (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Please pass `on` or `off`.")
            return
        await self.config.mcp_allow_discord_writes.set(parsed)
        await self.refresh_mcp_policy()
        label = "enabled" if parsed else "disabled"
        await ctx.send(f"MCP direct Discord write tools **{label}**.")

    @mcp_group.command(name="deliver")
    async def mcp_deliver(self, ctx: commands.Context, state: str) -> None:
        """Toggle whether MCP-invoked cog commands also post into Discord channels (`on`/`off`)."""
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Please pass `on` or `off`.")
            return
        await self.config.mcp_default_deliver_to_channel.set(parsed)
        await self.refresh_mcp_policy()
        mode = "deliver to channel" if parsed else "silent capture only"
        await ctx.send(f"MCP default command output mode set to **{mode}**.")

    @mcp_group.command(name="allowactor")
    async def mcp_allowactor(self, ctx: commands.Context, user: discord.User) -> None:
        """Allow a non-owner Discord user ID to act as the invoker in ``redbot_run_command``."""
        items = list(await self.config.mcp_allowed_actors() or [])
        if user.id in items:
            await ctx.send(f"{user.mention} is already an allowed MCP actor.")
            return
        items.append(user.id)
        await self.config.mcp_allowed_actors.set(items)
        await self.refresh_mcp_policy()
        await ctx.send(f"Added {user.mention} (`{user.id}`) to allowed MCP actors.")

    @mcp_group.command(name="denyactor")
    async def mcp_denyactor(self, ctx: commands.Context, user: discord.User) -> None:
        """Remove a user ID from extra MCP actors."""
        items = list(await self.config.mcp_allowed_actors() or [])
        if user.id not in items:
            await ctx.send(f"{user.mention} was not in allowed MCP actors.")
            return
        items.remove(user.id)
        await self.config.mcp_allowed_actors.set(items)
        await self.refresh_mcp_policy()
        await ctx.send(f"Removed {user.mention} (`{user.id}`) from allowed MCP actors.")

    @mcp_group.command(name="timeout")
    async def mcp_timeout(self, ctx: commands.Context, seconds: float) -> None:
        """Set default MCP cog command execution timeout in seconds (`1`-`60`)."""
        if not 1 <= seconds <= 60:
            await ctx.send("Timeout must be between `1` and `60` seconds.")
            return
        await self.config.mcp_command_timeout.set(float(seconds))
        await self.refresh_mcp_policy()
        await ctx.send(f"MCP command timeout set to `{seconds:.1f}s`.")

    @mcp_group.command(name="config")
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
            "Add this to `~/.hermes/config.yaml` (uses `GATEWAY_RELAY_SECRET` from `~/.hermes/.env`):\n"
            f"```yaml\n{yaml_snippet}\n```"
        )

    for fn in (
        mcp_view,
        mcp_toggle,
        mcp_mode,
        mcp_allowcog,
        mcp_denycog,
        mcp_removecog,
        mcp_allowcmd,
        mcp_denycmd,
        mcp_removecmd,
        mcp_discordwrites,
        mcp_deliver,
        mcp_allowactor,
        mcp_denyactor,
        mcp_timeout,
        mcp_config_snippet,
    ):
        setattr(MCPCommands, fn.callback.__name__, fn)


_attach_mcp_commands()
