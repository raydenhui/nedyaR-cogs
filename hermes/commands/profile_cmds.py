"""Owner-only Hermes multi-profile routing commands."""

from __future__ import annotations

from typing import Optional, Union

import discord
from redbot.core import commands

from ..policy import is_valid_profile_name, normalize_profile_name
from .guild_cmds import GuildCommands

_RESET_KEYWORDS = frozenset({"reset", "clear", "none", "unset"})


def _parse_profile_arg(raw: str) -> tuple[Optional[str], Optional[str]]:
    """Parse a profile name or reset keyword into ``(normalized_profile, error_message)``."""
    cleaned = normalize_profile_name(raw)
    if not cleaned:
        return None, "Profile name cannot be empty."
    if cleaned in _RESET_KEYWORDS:
        return None, None
    if not is_valid_profile_name(cleaned):
        return (
            None,
            "Invalid profile name. Use 1-64 lowercase characters (`a-z`, `0-9`, `-`, `_`) "
            "starting with a letter or digit, or `reset` to clear.",
        )
    return cleaned, None


def _multiplex_hint(profile: Optional[str]) -> str:
    if profile and profile != "default":
        return (
            f"\nMake sure profile `{profile}` exists on the Hermes host "
            "(`hermes profile create "
            f"{profile}`) and `hermes-gateway` is restarted so multiplex mode is active. "
            "See `[p]hermes profile guide`."
        )
    return ""


async def _set_map_entry(conf_attr, key_id: int, profile: Optional[str]) -> None:
    mapping = dict(await conf_attr() or {})
    key = str(int(key_id))
    if profile is None:
        mapping.pop(key, None)
    else:
        mapping[key] = profile
    await conf_attr.set(mapping)


def _format_entries(entries: tuple[tuple[int, str], ...], formatter) -> str:
    if not entries:
        return "None"
    lines = [formatter(item_id, prof) for item_id, prof in entries]
    text = "\n".join(lines)
    if len(text) > 1000:
        text = text[:997] + "..."
    return text


class ProfileCommands:
    """Owner-only commands under ``[p]hermes profile`` governing profile routing."""

    @GuildCommands.hermes_profile.command(name="view")
    async def profile_view(self, ctx: commands.Context) -> None:
        """Show all DM, guild, and channel profile routing rules."""
        policy = await self.refresh_profile_policy()

        dm_users = _format_entries(
            policy.dm_user_profiles,
            lambda uid, prof: f"<@{uid}> (`{uid}`) -> `{prof}`",
        )
        guilds_text = _format_entries(
            policy.guild_profiles,
            lambda gid, prof: (
                f"**{g.name}** (`{gid}`) -> `{prof}`"
                if (g := self.bot.get_guild(gid)) is not None
                else f"Guild `{gid}` -> `{prof}`"
            ),
        )
        channels_text = _format_entries(
            policy.channel_profiles,
            lambda cid, prof: (
                f"{ch.mention} (`{cid}`) -> `{prof}`"
                if (ch := self.bot.get_channel(cid)) is not None
                else f"Channel `{cid}` -> `{prof}`"
            ),
        )

        embed = discord.Embed(
            title="Hermes Multi-Profile Routing",
            color=await ctx.embed_colour(),
        )
        embed.add_field(
            name="Owner DM Profile",
            value=f"`{policy.dm_owner_profile}`" if policy.dm_owner_profile else "`default` (unpinned)",
            inline=True,
        )
        embed.add_field(
            name="Default DM Profile",
            value=f"`{policy.dm_default_profile}`" if policy.dm_default_profile else "`default` (unpinned)",
            inline=True,
        )
        embed.add_field(
            name="Default Guild Profile",
            value=(
                f"`{policy.guild_default_profile}`"
                if policy.guild_default_profile
                else "`default` (unpinned)"
            ),
            inline=True,
        )
        embed.add_field(name="Per-User DM Overrides", value=dm_users, inline=False)
        embed.add_field(name="Per-Guild Overrides", value=guilds_text, inline=False)
        embed.add_field(name="Per-Channel / Thread Overrides", value=channels_text, inline=False)
        embed.set_footer(
            text="Precedence — DM: user > owner > dm default | Guild: channel/parent > guild > guild default"
        )
        await ctx.send(embed=embed)

    @GuildCommands.hermes_profile.command(name="owner")
    async def profile_owner(self, ctx: commands.Context, profile: str) -> None:
        """Set the Hermes profile used for bot-owner DMs (or ``reset``)."""
        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await self.config.profile_dm_owner.set(parsed)
        await self.refresh_profile_policy()
        if parsed is None:
            await ctx.send("Cleared the owner DM profile override (now unpinned).")
        else:
            await ctx.send(f"Owner DMs will route to profile `{parsed}`.{_multiplex_hint(parsed)}")

    @GuildCommands.hermes_profile.command(name="dm")
    async def profile_dm(self, ctx: commands.Context, profile: str) -> None:
        """Set the default Hermes profile for non-owner DMs (or ``reset``)."""
        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await self.config.profile_dm_default.set(parsed)
        await self.refresh_profile_policy()
        if parsed is None:
            await ctx.send("Cleared the default DM profile override (now unpinned).")
        else:
            await ctx.send(f"Default DMs will route to profile `{parsed}`.{_multiplex_hint(parsed)}")

    @GuildCommands.hermes_profile.command(name="user")
    async def profile_user(
        self, ctx: commands.Context, user: discord.User, profile: str
    ) -> None:
        """Route a specific user's DMs to ``profile`` (or ``reset``)."""
        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await _set_map_entry(self.config.profile_dm_users, user.id, parsed)
        await self.refresh_profile_policy()
        if parsed is None:
            await ctx.send(f"Cleared DM profile override for {user.mention} (`{user.id}`).")
        else:
            await ctx.send(
                f"DMs from {user.mention} (`{user.id}`) will route to profile `{parsed}`."
                f"{_multiplex_hint(parsed)}"
            )

    @GuildCommands.hermes_profile.command(name="guilddefault")
    async def profile_guilddefault(self, ctx: commands.Context, profile: str) -> None:
        """Set the fallback Hermes profile for all servers without an override (or ``reset``)."""
        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await self.config.profile_guild_default.set(parsed)
        await self.refresh_profile_policy()
        if parsed is None:
            await ctx.send("Cleared the global default guild profile (now unpinned).")
        else:
            await ctx.send(
                f"Servers without a specific override will route to profile `{parsed}`."
                f"{_multiplex_hint(parsed)}"
            )

    @GuildCommands.hermes_profile.command(name="guild")
    async def profile_guild(
        self,
        ctx: commands.Context,
        profile: str,
        guild_id: Optional[int] = None,
    ) -> None:
        """Route a server to ``profile`` (uses current server when ``guild_id`` is omitted)."""
        target_gid = guild_id if guild_id is not None else (ctx.guild.id if ctx.guild else None)
        if target_gid is None:
            await ctx.send("Run this command inside a server or pass an explicit `guild_id`.")
            return
        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await _set_map_entry(self.config.profile_guilds, target_gid, parsed)
        await self.refresh_profile_policy()
        guild_obj = self.bot.get_guild(target_gid)
        label = f"**{guild_obj.name}** (`{target_gid}`)" if guild_obj else f"guild `{target_gid}`"
        if parsed is None:
            await ctx.send(f"Cleared profile override for {label}.")
        else:
            await ctx.send(f"{label} will route to profile `{parsed}`.{_multiplex_hint(parsed)}")

    @GuildCommands.hermes_profile.command(name="channel")
    async def profile_channel(
        self,
        ctx: commands.Context,
        profile: str,
        channel: Optional[Union[discord.TextChannel, discord.Thread, int]] = None,
    ) -> None:
        """Route a channel or thread to ``profile`` (uses current channel when omitted)."""
        if channel is None:
            if ctx.guild is None:
                await ctx.send("Run this command inside a server channel or pass a channel ID.")
                return
            target_id = ctx.channel.id
            label = ctx.channel.mention
        elif isinstance(channel, int):
            target_id = channel
            resolved = self.bot.get_channel(channel)
            label = f"{resolved.mention} (`{channel}`)" if resolved else f"channel `{channel}`"
        else:
            target_id = channel.id
            label = channel.mention

        parsed, error = _parse_profile_arg(profile)
        if error:
            await ctx.send(error)
            return
        await _set_map_entry(self.config.profile_channels, target_id, parsed)
        await self.refresh_profile_policy()
        if parsed is None:
            await ctx.send(f"Cleared profile override for {label}.")
        else:
            await ctx.send(f"{label} will route to profile `{parsed}`.{_multiplex_hint(parsed)}")

    @GuildCommands.hermes_profile.command(name="guide")
    async def profile_guide(self, ctx: commands.Context) -> None:
        """Show setup steps for routing owner DMs to ``default`` and servers to a Docker sandbox."""
        text = (
            "**Hermes Multi-Profile Sandbox Setup**\n\n"
            "1. On the Hermes host, create a sandbox profile and set its terminal backend to Docker:\n"
            "```sh\n"
            "hermes profile create sandbox\n"
            "hermes -p sandbox config set terminal.backend docker\n"
            "```\n"
            "2. Leave `mcp_servers.redbot` out of `~/.hermes/profiles/sandbox/config.yaml` and do not "
            "copy `GATEWAY_RELAY_SECRET` into `~/.hermes/profiles/sandbox/.env` so sandbox sessions stay isolated.\n"
            "3. Restart `hermes-gateway` (`hermes gateway restart` or `systemctl --user restart hermes-gateway`) "
            "so multiplex mode serves both `default` and `sandbox`.\n"
            "   **Security note:** Hermes ignores `source.profile` if multiplex mode is off (fewer than 2 profiles).\n"
            "4. Configure Redbot profile routing (bot owner only):\n"
            "```\n"
            "[p]hermes profile owner default\n"
            "[p]hermes profile dm sandbox\n"
            "[p]hermes profile guilddefault sandbox\n"
            "[p]hermes profile view\n"
            "```"
        )
        await ctx.send(text)
