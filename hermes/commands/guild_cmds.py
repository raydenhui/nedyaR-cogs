"""Guild admin and per-user DM configuration commands for Hermes Relay."""

from __future__ import annotations

from typing import Optional, Union

import discord
from redbot.core import commands


def _parse_bool_arg(value: str) -> Optional[bool]:
    lowered = value.strip().lower()
    if lowered in ("on", "true", "yes", "1", "enable", "enabled"):
        return True
    if lowered in ("off", "false", "no", "0", "disable", "disabled"):
        return False
    return None


async def _add_channel_id(conf_attr, channel_id: int) -> bool:
    items = list(await conf_attr() or [])
    if channel_id in items:
        return False
    items.append(channel_id)
    await conf_attr.set(items)
    return True


async def _remove_channel_id(conf_attr, channel_id: int) -> bool:
    items = list(await conf_attr() or [])
    if channel_id not in items:
        return False
    items.remove(channel_id)
    await conf_attr.set(items)
    return True


def _format_channel_mentions(guild: discord.Guild, ids: list[int]) -> str:
    if not ids:
        return "None"
    parts = []
    for cid in ids:
        ch = guild.get_channel_or_thread(cid)
        parts.append(ch.mention if ch else f"`{cid}`")
    return ", ".join(parts)


class GuildCommands:
    """Guild-level Discord configuration commands under ``[p]hermes``."""

    @commands.group(name="hermes")
    async def hermes(self, ctx: commands.Context) -> None:
        """Manage the native Hermes Agent Relay connector."""

    @hermes.group(name="relay")
    @commands.is_owner()
    async def hermes_relay(self, ctx: commands.Context) -> None:
        """Manage the Hermes Relay WebSocket + HTTP server (bot owner only)."""

    @hermes.group(name="dm")
    @commands.is_owner()
    async def hermes_dm(self, ctx: commands.Context) -> None:
        """Manage global DM access controls for Hermes (bot owner only)."""

    @hermes.group(name="mcp")
    @commands.is_owner()
    async def hermes_mcp(self, ctx: commands.Context) -> None:
        """Manage the embedded Redbot MCP server and cog-control policy (bot owner only)."""

    @hermes.group(name="profile")
    @commands.is_owner()
    async def hermes_profile(self, ctx: commands.Context) -> None:
        """Route Discord DMs, servers, and channels to Hermes Agent profiles (bot owner only)."""

    @hermes.group(name="economy", invoke_without_command=True)
    async def hermes_economy(self, ctx: commands.Context) -> None:
        """Manage usage-based Redbot Economy billing for Hermes turns."""
        await self._send_economy_view(ctx)

    @hermes.command(name="toggle")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def hermes_toggle(self, ctx: commands.Context) -> None:
        """Enable or disable Hermes Relay responses in this server."""
        guild_conf = self.config.guild(ctx.guild)
        enabled = not await guild_conf.enabled()
        await guild_conf.enabled.set(enabled)
        await self.refresh_guild_policy(ctx.guild.id)
        state = "enabled" if enabled else "disabled"
        await ctx.send(f"Hermes agent **{state}** in **{ctx.guild.name}**.")

    # ── Channel allowlist / free-response / ignored / no-thread ──────────

    @hermes.group(name="channel", invoke_without_command=True)
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_channel(self, ctx: commands.Context) -> None:
        """Manage allowed channels (empty list allows all non-ignored channels)."""
        ids = await self.config.guild(ctx.guild).allowed_channels()
        await ctx.send(f"Allowed channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes_channel.command(name="add")
    async def hermes_channel_add(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        added = await _add_channel_id(self.config.guild(ctx.guild).allowed_channels, target.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Added {target.mention} to allowed Hermes channels.")
        else:
            await ctx.send(f"{target.mention} is already in allowed channels.")

    @hermes_channel.command(name="remove")
    async def hermes_channel_remove(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        removed = await _remove_channel_id(self.config.guild(ctx.guild).allowed_channels, target.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed {target.mention} from allowed Hermes channels.")
        else:
            await ctx.send(f"{target.mention} is not in allowed channels.")

    @hermes_channel.command(name="list")
    async def hermes_channel_list(self, ctx: commands.Context) -> None:
        ids = await self.config.guild(ctx.guild).allowed_channels()
        await ctx.send(f"Allowed channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes.group(name="freeresponse", aliases=["free"], invoke_without_command=True)
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_freeresponse(self, ctx: commands.Context) -> None:
        """Manage mention-free channels where Hermes answers every message."""
        ids = await self.config.guild(ctx.guild).free_response_channels()
        await ctx.send(f"Free-response channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes_freeresponse.command(name="add")
    async def hermes_freeresponse_add(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        added = await _add_channel_id(
            self.config.guild(ctx.guild).free_response_channels, target.id
        )
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Added {target.mention} to free-response channels.")
        else:
            await ctx.send(f"{target.mention} is already a free-response channel.")

    @hermes_freeresponse.command(name="remove")
    async def hermes_freeresponse_remove(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        removed = await _remove_channel_id(
            self.config.guild(ctx.guild).free_response_channels, target.id
        )
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed {target.mention} from free-response channels.")
        else:
            await ctx.send(f"{target.mention} is not in free-response channels.")

    @hermes_freeresponse.command(name="list")
    async def hermes_freeresponse_list(self, ctx: commands.Context) -> None:
        ids = await self.config.guild(ctx.guild).free_response_channels()
        await ctx.send(f"Free-response channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes.group(name="ignore", invoke_without_command=True)
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_ignore(self, ctx: commands.Context) -> None:
        """Manage channels where Hermes never responds."""
        ids = await self.config.guild(ctx.guild).ignored_channels()
        await ctx.send(f"Ignored channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes_ignore.command(name="add")
    async def hermes_ignore_add(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        added = await _add_channel_id(self.config.guild(ctx.guild).ignored_channels, target.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Added {target.mention} to ignored channels.")
        else:
            await ctx.send(f"{target.mention} is already ignored.")

    @hermes_ignore.command(name="remove")
    async def hermes_ignore_remove(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        removed = await _remove_channel_id(self.config.guild(ctx.guild).ignored_channels, target.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed {target.mention} from ignored channels.")
        else:
            await ctx.send(f"{target.mention} is not in ignored channels.")

    @hermes_ignore.command(name="list")
    async def hermes_ignore_list(self, ctx: commands.Context) -> None:
        ids = await self.config.guild(ctx.guild).ignored_channels()
        await ctx.send(f"Ignored channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes.group(name="nothread", invoke_without_command=True)
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_nothread(self, ctx: commands.Context) -> None:
        """Manage channels that stay inline instead of auto-threading."""
        ids = await self.config.guild(ctx.guild).no_thread_channels()
        await ctx.send(f"No-thread channels: {_format_channel_mentions(ctx.guild, ids)}")

    @hermes_nothread.command(name="add")
    async def hermes_nothread_add(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        added = await _add_channel_id(self.config.guild(ctx.guild).no_thread_channels, target.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Added {target.mention} to no-thread channels.")
        else:
            await ctx.send(f"{target.mention} is already in no-thread channels.")

    @hermes_nothread.command(name="remove")
    async def hermes_nothread_remove(
        self,
        ctx: commands.Context,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
    ) -> None:
        target = channel or ctx.channel
        removed = await _remove_channel_id(
            self.config.guild(ctx.guild).no_thread_channels, target.id
        )
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed {target.mention} from no-thread channels.")
        else:
            await ctx.send(f"{target.mention} is not in no-thread channels.")

    @hermes_nothread.command(name="list")
    async def hermes_nothread_list(self, ctx: commands.Context) -> None:
        ids = await self.config.guild(ctx.guild).no_thread_channels()
        await ctx.send(f"No-thread channels: {_format_channel_mentions(ctx.guild, ids)}")

    # ── Behavior settings ────────────────────────────────────────────────

    @hermes.group(name="setting")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def hermes_setting(self, ctx: commands.Context) -> None:
        """Adjust Hermes mention, threading, backfill, and reaction settings."""

    async def _set_bool_setting(
        self, ctx: commands.Context, key: str, label: str, value: str
    ) -> None:
        parsed = _parse_bool_arg(value)
        if parsed is None:
            await ctx.send("Invalid boolean. Use `on` or `off`.")
            return
        await self.config.guild(ctx.guild).set_raw(key, value=parsed)
        await self.refresh_guild_policy(ctx.guild.id)
        await ctx.send(f"{label} set to `{'on' if parsed else 'off'}`.")

    @hermes_setting.command(name="mention")
    async def setting_mention(self, ctx: commands.Context, state: str) -> None:
        """Require @mention or reply in regular channels (`on`/`off`)."""
        await self._set_bool_setting(ctx, "require_mention", "Require mention", state)

    @hermes_setting.command(name="threadmention")
    async def setting_threadmention(self, ctx: commands.Context, state: str) -> None:
        """Require @mention inside threads (`on`/`off`)."""
        await self._set_bool_setting(ctx, "thread_require_mention", "Thread require mention", state)

    @hermes_setting.command(name="autothread")
    async def setting_autothread(self, ctx: commands.Context, state: str) -> None:
        """Auto-create a thread on @mention in text channels (`on`/`off`)."""
        await self._set_bool_setting(ctx, "auto_thread", "Auto-thread", state)

    @hermes_setting.command(name="freeautothread")
    async def setting_freeautothread(self, ctx: commands.Context, state: str) -> None:
        """Auto-create threads in free-response channels (`on`/`off`)."""
        await self._set_bool_setting(
            ctx, "free_response_auto_thread", "Free-response auto-thread", state
        )

    @hermes_setting.command(name="backfill")
    async def setting_backfill(self, ctx: commands.Context, state: str) -> None:
        """Attach recent channel scrollback when mentioned (`on`/`off`)."""
        await self._set_bool_setting(ctx, "history_backfill", "History backfill", state)

    @hermes_setting.command(name="backfilllimit")
    async def setting_backfilllimit(self, ctx: commands.Context, limit: int) -> None:
        """Set max messages scanned for history backfill (`1`-`50`)."""
        if not 1 <= limit <= 50:
            await ctx.send("Backfill limit must be between `1` and `50`.")
            return
        await self.config.guild(ctx.guild).history_backfill_limit.set(limit)
        await self.refresh_guild_policy(ctx.guild.id)
        await ctx.send(f"History backfill limit set to `{limit}`.")

    @hermes_setting.command(name="reactions")
    async def setting_reactions(self, ctx: commands.Context, state: str) -> None:
        """Toggle 👀/✅/❌ status reactions (`on`/`off`)."""
        await self._set_bool_setting(ctx, "reactions", "Reactions", state)

    @hermes_setting.command(name="ignoreothermentions")
    async def setting_ignoreothermentions(self, ctx: commands.Context, state: str) -> None:
        """Ignore messages mentioning other users without mentioning the bot (`on`/`off`)."""
        await self._set_bool_setting(
            ctx, "ignore_other_mentions", "Ignore other mentions", state
        )

    @hermes_setting.command(name="replymode")
    async def setting_replymode(self, ctx: commands.Context, mode: str) -> None:
        """Set Discord reply-reference mode (`first`, `all`, or `off`)."""
        lowered = mode.strip().lower()
        if lowered not in ("first", "all", "off"):
            await ctx.send("Invalid reply mode. Choose `first`, `all`, or `off`.")
            return
        await self.config.guild(ctx.guild).reply_to_mode.set(lowered)
        await self.refresh_guild_policy(ctx.guild.id)
        await ctx.send(f"Reply mode set to `{lowered}`.")

    @hermes_setting.command(name="allowbots")
    async def setting_allowbots(self, ctx: commands.Context, mode: str) -> None:
        """Set handling of other bots/webhooks (`none`, `mentions`, or `all`)."""
        lowered = mode.strip().lower()
        if lowered not in ("none", "mentions", "all"):
            await ctx.send("Invalid allow-bots mode. Choose `none`, `mentions`, or `all`.")
            return
        await self.config.guild(ctx.guild).allow_bots.set(lowered)
        await self.refresh_guild_policy(ctx.guild.id)
        await ctx.send(f"Allow bots mode set to `{lowered}`.")

    @hermes_setting.command(name="ignoreprefix")
    async def setting_ignoreprefix(self, ctx: commands.Context, state: str) -> None:
        """Ignore messages starting with the bot's command prefix (`on`/`off`)."""
        await self._set_bool_setting(ctx, "ignore_command_prefix", "Ignore command prefix", state)

    # ── Guild authorization ──────────────────────────────────────────────

    @hermes.group(name="allow")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def hermes_allow(self, ctx: commands.Context) -> None:
        """Authorize Discord users or roles to talk to Hermes."""

    @hermes_allow.command(name="user")
    async def allow_user(self, ctx: commands.Context, user: discord.Member) -> None:
        added = await _add_channel_id(self.config.guild(ctx.guild).allowed_users, user.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Authorized user {user.mention}.")
        else:
            await ctx.send(f"{user.mention} is already authorized.")

    @hermes_allow.command(name="role")
    async def allow_role(self, ctx: commands.Context, role: discord.Role) -> None:
        added = await _add_channel_id(self.config.guild(ctx.guild).allowed_roles, role.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Authorized role **{role.name}**.")
        else:
            await ctx.send(f"Role **{role.name}** is already authorized.")

    @hermes_allow.command(name="all")
    async def allow_all(self, ctx: commands.Context, state: str) -> None:
        """Allow every member in this server to talk to Hermes (`on`/`off`)."""
        await self._set_bool_setting(ctx, "allow_all_users", "Allow all users", state)

    @hermes.group(name="deny")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def hermes_deny(self, ctx: commands.Context) -> None:
        """Remove Discord users or roles from the Hermes allowlist."""

    @hermes_deny.command(name="user")
    async def deny_user(self, ctx: commands.Context, user: discord.Member) -> None:
        removed = await _remove_channel_id(self.config.guild(ctx.guild).allowed_users, user.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed {user.mention} from allowed users.")
        else:
            await ctx.send(f"{user.mention} was not in allowed users.")

    @hermes_deny.command(name="role")
    async def deny_role(self, ctx: commands.Context, role: discord.Role) -> None:
        removed = await _remove_channel_id(self.config.guild(ctx.guild).allowed_roles, role.id)
        await self.refresh_guild_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed role **{role.name}** from allowed roles.")
        else:
            await ctx.send(f"Role **{role.name}** was not in allowed roles.")

    @hermes.command(name="view")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_view(self, ctx: commands.Context) -> None:
        """Display the current Hermes configuration for this server."""
        policy = await self.refresh_guild_policy(ctx.guild.id)
        relay_state = (
            "Connected"
            if self.relay_server.is_connected
            else ("Listening (waiting for gateway)" if self.relay_server.is_listening else "Stopped")
        )
        users = ", ".join(f"<@{uid}>" for uid in policy.allowed_users) or "None (owners only)"
        roles = ", ".join(f"<@&{rid}>" for rid in policy.allowed_roles) or "None"

        embed = discord.Embed(title="Hermes Agent Settings", color=await ctx.embed_colour())
        embed.add_field(name="Enabled", value="Yes" if policy.enabled else "No", inline=True)
        embed.add_field(name="Relay Status", value=relay_state, inline=True)
        embed.add_field(
            name="Allow All Users", value="Yes" if policy.allow_all_users else "No", inline=True
        )
        embed.add_field(
            name="Allowed Channels",
            value=(
                _format_channel_mentions(ctx.guild, list(policy.allowed_channels))
                if policy.allowed_channels
                else "All non-ignored"
            ),
            inline=False,
        )
        embed.add_field(
            name="Free-Response Channels",
            value=_format_channel_mentions(ctx.guild, list(policy.free_response_channels)),
            inline=False,
        )
        embed.add_field(
            name="Ignored Channels",
            value=_format_channel_mentions(ctx.guild, list(policy.ignored_channels)),
            inline=False,
        )
        embed.add_field(
            name="No-Thread Channels",
            value=_format_channel_mentions(ctx.guild, list(policy.no_thread_channels)),
            inline=False,
        )
        embed.add_field(
            name="Behavior",
            value=(
                f"require_mention=`{policy.require_mention}` | "
                f"auto_thread=`{policy.auto_thread}` | "
                f"free_auto_thread=`{policy.free_response_auto_thread}` | "
                f"backfill=`{policy.history_backfill}` ({policy.history_backfill_limit}) | "
                f"reactions=`{policy.reactions}` | "
                f"reply_mode=`{policy.reply_to_mode}` | "
                f"ignore_prefix=`{policy.ignore_command_prefix}`"
            ),
            inline=False,
        )
        embed.add_field(name="Allowed Users", value=users, inline=True)
        embed.add_field(name="Allowed Roles", value=roles, inline=True)

        profile_policy = await self.refresh_profile_policy()
        guild_profiles = profile_policy.guild_map()
        if ctx.guild.id in guild_profiles:
            profile_line = f"`{guild_profiles[ctx.guild.id]}` (guild override)"
        elif profile_policy.guild_default_profile:
            profile_line = f"`{profile_policy.guild_default_profile}` (global guild default)"
        else:
            profile_line = "`default` (unpinned)"
        chan_overrides = []
        for cid, pname in profile_policy.channel_profiles:
            ch = ctx.guild.get_channel_or_thread(cid)
            if ch is not None:
                chan_overrides.append(f"{ch.mention} -> `{pname}`")
        if chan_overrides:
            joined = ", ".join(chan_overrides)
            if len(joined) > 850:
                joined = joined[:847] + "..."
            profile_line += f"\nChannel overrides: {joined}"
        embed.add_field(name="Hermes Profile", value=profile_line, inline=False)

        global_mcp = await self.refresh_mcp_policy()
        guild_mcp = await self.refresh_guild_mcp_policy(ctx.guild.id)
        if not global_mcp.enabled:
            mcp_text = "Disabled (global `/mcp` endpoint off)"
        elif not guild_mcp.enabled:
            mcp_text = "Disabled (owner can enable with `[p]hermes mcp toggle`)"
        else:
            writes_lbl = "on" if guild_mcp.allow_discord_writes else "off"
            mcp_text = f"Enabled (`{guild_mcp.command_mode}`, writes=`{writes_lbl}`)"
        embed.add_field(name="MCP Status", value=mcp_text, inline=False)

        econ_policy = await self.refresh_guild_economy_policy(ctx.guild.id)
        if econ_policy.enabled:
            econ_text = (
                f"Enabled (mode=`{econ_policy.usage_mode}`, "
                f"in=`{econ_policy.credits_per_1k_input:g}`/1k, "
                f"out=`{econ_policy.credits_per_1k_output:g}`/1k, "
                f"notify=`{econ_policy.notify_mode}`)"
            )
        else:
            econ_text = "Disabled (enable with `[p]hermes economy toggle`)"
        embed.add_field(name="Economy Billing", value=econ_text, inline=False)

        await ctx.send(embed=embed)


class DMCommands:
    """User-level DM opt-in commands under ``[p]hermesdm``."""

    @commands.group(name="hermesdm")
    async def hermesdm(self, ctx: commands.Context) -> None:
        """Manage your personal Hermes DM opt-in status."""

    @hermesdm.command(name="toggle")
    async def hermesdm_toggle(self, ctx: commands.Context) -> None:
        """Opt in or out of Hermes DMs (used when DM policy is ``optin``)."""
        user_conf = self.config.user(ctx.author)
        enabled = not await user_conf.dm_enabled()
        await user_conf.dm_enabled.set(enabled)
        if enabled:
            await ctx.send("Hermes DM opt-in **enabled**.")
        else:
            await ctx.send("Hermes DM opt-in **disabled**.")

    @hermesdm.command(name="view")
    async def hermesdm_view(self, ctx: commands.Context) -> None:
        """View the global DM policy and your personal DM opt-in status."""
        dm_policy = await self.get_dm_policy()
        opted_in = bool(await self.config.user(ctx.author).dm_enabled())
        embed = discord.Embed(title="Hermes DM Settings", color=await ctx.embed_colour())
        embed.add_field(name="Global DM Policy", value=f"`{dm_policy.mode}`", inline=True)
        embed.add_field(name="Your Opt-In", value="Yes" if opted_in else "No", inline=True)
        await ctx.send(embed=embed)
