"""Official Redbot Economy billing management commands under ``[p]hermes economy``."""

from __future__ import annotations

import math
from typing import Optional

import discord
from redbot.core import bank, commands

from ..economy import (
    VALID_NOTIFY_MODES,
    VALID_ROUNDING_MODES,
    VALID_USAGE_MODES,
    EconomyPolicy,
)
from .guild_cmds import GuildCommands, _add_channel_id, _parse_bool_arg, _remove_channel_id


class EconomyCommands:
    """Commands under ``[p]hermes economy`` governing usage-based billing."""

    def _econ_scope_target(self, ctx: commands.Context) -> tuple[object, Optional[int], str, str]:
        """Return ``(config_target, guild_id, config_prefix, scope_label)``."""
        if ctx.guild is not None:
            return (
                self.config.guild(ctx.guild),
                ctx.guild.id,
                "economy_",
                f"server **{ctx.guild.name}**",
            )
        return self.config, None, "dm_economy_", "global DMs"

    async def _refresh_econ_scope(self, guild_id: Optional[int]) -> EconomyPolicy:
        if guild_id is not None:
            return await self.refresh_guild_economy_policy(guild_id)
        return await self.refresh_dm_economy_policy()

    async def _set_econ_value(self, ctx: commands.Context, field: str, value: object) -> EconomyPolicy:
        target, guild_id, prefix, _ = self._econ_scope_target(ctx)
        await getattr(target, f"{prefix}{field}").set(value)
        return await self._refresh_econ_scope(guild_id)

    async def _get_econ_value(self, ctx: commands.Context, field: str) -> object:
        target, _guild_id, prefix, _ = self._econ_scope_target(ctx)
        return await getattr(target, f"{prefix}{field}")()

    async def _require_economy_manager(self, ctx: commands.Context) -> bool:
        """Verify caller can edit Economy billing settings for this scope."""
        is_owner = await self.bot.is_owner(ctx.author)
        if is_owner:
            return True

        is_global = bool(await bank.is_global())
        if ctx.guild is None:
            await ctx.send("Only bot owners can manage global DM economy settings.")
            return False

        if is_global:
            await ctx.send(
                "Red Bank is in **global** mode, so only bot owners can change Hermes Economy settings."
            )
            return False

        is_admin = bool(await self.bot.is_admin(ctx.author))
        manage_guild = bool(getattr(ctx.author.guild_permissions, "manage_guild", False))
        if is_admin or manage_guild:
            return True

        await ctx.send("You need server admin or `Manage Server` permission to configure Economy billing.")
        return False

    async def _send_economy_view(self, ctx: commands.Context) -> None:
        is_owner = await self.bot.is_owner(ctx.author)
        if ctx.guild is None and not is_owner:
            await ctx.send(
                "Global DM economy settings can only be inspected by bot owners. "
                "Use `[p]hermes economy usage` to check your own DM usage."
            )
            return

        is_global = bool(await bank.is_global())
        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        econ_cog_loaded = self.bot.get_cog("Economy") is not None

        if ctx.guild is not None:
            policy = await self.refresh_guild_economy_policy(ctx.guild.id)
            title = f"Hermes Economy Billing — {ctx.guild.name}"
        else:
            policy = await self.refresh_dm_economy_policy()
            title = "Hermes Economy Billing (Global DMs)"

        embed = discord.Embed(title=title, color=await ctx.embed_colour())
        embed.add_field(name="Enabled", value="Yes" if policy.enabled else "No", inline=True)
        embed.add_field(
            name="Red Bank Mode",
            value="Global" if is_global else "Per-Server (Local)",
            inline=True,
        )
        embed.add_field(
            name="Official Economy Cog",
            value="Loaded" if econ_cog_loaded else "Not loaded (Bank still active)",
            inline=True,
        )
        embed.add_field(name="Currency", value=currency, inline=True)
        embed.add_field(name="Usage Mode", value=f"`{policy.usage_mode}`", inline=True)
        embed.add_field(name="Notify Mode", value=f"`{policy.notify_mode}`", inline=True)

        formula = (
            f"Base: `{policy.base_cost:,}` | "
            f"Input: `{policy.credits_per_1k_input:g}` / 1k tok | "
            f"Output: `{policy.credits_per_1k_output:g}` / 1k tok | "
            f"Cached Read: `{policy.credits_per_1k_cache_read:g}` / 1k tok"
        )
        embed.add_field(name="Pricing Formula", value=formula, inline=False)

        max_lbl = f"{policy.max_charge:,}" if policy.max_charge > 0 else "Unlimited"
        bounds = (
            f"Min charge: `{policy.min_charge:,}` | "
            f"Max charge: `{max_lbl}` | "
            f"Min balance required: `{policy.min_balance:,}` | "
            f"Rounding: `{policy.rounding}` | "
            f"Est. chars/tok: `{policy.chars_per_token:g}`"
        )
        embed.add_field(name="Charge Bounds & Rounding", value=bounds, inline=False)

        wh_count = self.relay_server.usage_webhook_count
        embed.add_field(
            name="Exact Telemetry (`/relay/usage`)",
            value=f"Active ({wh_count} webhook event(s))" if wh_count > 0 else "No webhook events yet (fallback estimate active)",
            inline=True,
        )
        embed.add_field(
            name="Exempt Owners",
            value="Yes" if policy.exempt_owners else "No",
            inline=True,
        )
        embed.add_field(
            name="Bill Control Commands",
            value="Yes" if policy.charge_free_commands else "No (control commands free)",
            inline=True,
        )

        exempt_users = ", ".join(f"<@{uid}>" for uid in policy.exempt_users) or "None"
        embed.add_field(name="Exempt Users", value=exempt_users, inline=True)
        if ctx.guild is not None:
            exempt_roles = ", ".join(f"<@&{rid}>" for rid in policy.exempt_roles) or "None"
            embed.add_field(name="Exempt Roles", value=exempt_roles, inline=True)

        await ctx.send(embed=embed)

    @GuildCommands.hermes_economy.command(name="view", aliases=["status"])
    async def economy_view(self, ctx: commands.Context) -> None:
        """Show Economy billing settings and webhook telemetry status."""
        await self._send_economy_view(ctx)

    @GuildCommands.hermes_economy.command(name="toggle")
    async def economy_toggle(self, ctx: commands.Context) -> None:
        """Enable or disable usage-based Economy billing for this scope."""
        if not await self._require_economy_manager(ctx):
            return
        current = bool(await self._get_econ_value(ctx, "enabled"))
        new_state = not current
        if ctx.guild is None and new_state and not await bank.is_global():
            await ctx.send(
                "Red Bank is currently set to **per-server (local)** mode. "
                "DM billing only works when Bank is **global** (`[p]bankset toggleglobal`)."
            )
            return
        await self._set_econ_value(ctx, "enabled", new_state)
        _, _, _, scope_label = self._econ_scope_target(ctx)
        label = "enabled" if new_state else "disabled"
        await ctx.send(f"Hermes Economy billing **{label}** for {scope_label}.")

    @GuildCommands.hermes_economy.command(name="rates")
    async def economy_rates(
        self,
        ctx: commands.Context,
        input_per_1k: float,
        output_per_1k: float,
        cache_read_per_1k: Optional[float] = None,
    ) -> None:
        """Set credits charged per 1,000 input, output, and cached-read tokens."""
        if not await self._require_economy_manager(ctx):
            return
        values = [input_per_1k, output_per_1k] + ([cache_read_per_1k] if cache_read_per_1k is not None else [])
        if any(math.isnan(v) or math.isinf(v) or v < 0 for v in values):
            await ctx.send("Rates must be non-negative finite numbers.")
            return

        await self._set_econ_value(ctx, "credits_per_1k_input", float(input_per_1k))
        await self._set_econ_value(ctx, "credits_per_1k_output", float(output_per_1k))
        if cache_read_per_1k is not None:
            policy = await self._set_econ_value(
                ctx, "credits_per_1k_cache_read", float(cache_read_per_1k)
            )
        else:
            _, guild_id, _, _ = self._econ_scope_target(ctx)
            policy = await self._refresh_econ_scope(guild_id)

        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        await ctx.send(
            f"Updated Hermes token rates ({currency} per 1k tokens): "
            f"input=`{policy.credits_per_1k_input:g}`, "
            f"output=`{policy.credits_per_1k_output:g}`, "
            f"cache_read=`{policy.credits_per_1k_cache_read:g}`."
        )

    @GuildCommands.hermes_economy.command(name="base")
    async def economy_base(self, ctx: commands.Context, credits: int) -> None:
        """Set flat base credits added to every billable turn (default ``0``)."""
        if not await self._require_economy_manager(ctx):
            return
        if credits < 0:
            await ctx.send("Base cost must be `0` or higher.")
            return
        await self._set_econ_value(ctx, "base_cost", int(credits))
        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        await ctx.send(f"Hermes base cost per billable turn set to **{credits:,} {currency}**.")

    @GuildCommands.hermes_economy.command(name="mincharge")
    async def economy_mincharge(self, ctx: commands.Context, credits: int) -> None:
        """Set minimum credits charged for any non-empty billable turn (default ``1``)."""
        if not await self._require_economy_manager(ctx):
            return
        if credits < 0:
            await ctx.send("Minimum charge must be `0` or higher.")
            return
        max_charge = int(await self._get_econ_value(ctx, "max_charge") or 0)
        if 0 < max_charge < credits:
            await ctx.send("Minimum charge cannot exceed the configured maximum charge.")
            return
        await self._set_econ_value(ctx, "min_charge", int(credits))
        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        await ctx.send(f"Hermes minimum turn charge set to **{credits:,} {currency}**.")

    @GuildCommands.hermes_economy.command(name="maxcharge")
    async def economy_maxcharge(self, ctx: commands.Context, credits: int) -> None:
        """Set maximum credits charged per turn (``0`` = unlimited)."""
        if not await self._require_economy_manager(ctx):
            return
        if credits < 0:
            await ctx.send("Maximum charge must be `0` (unlimited) or higher.")
            return
        min_charge = int(await self._get_econ_value(ctx, "min_charge") or 0)
        if 0 < credits < min_charge:
            await ctx.send(
                "Maximum charge cannot be less than minimum charge (or pass `0` for unlimited)."
            )
            return
        await self._set_econ_value(ctx, "max_charge", int(credits))
        if credits == 0:
            await ctx.send("Hermes maximum turn charge set to **unlimited**.")
        else:
            currency = str(await bank.get_currency_name(ctx.guild) or "credits")
            await ctx.send(f"Hermes maximum turn charge set to **{credits:,} {currency}**.")

    @GuildCommands.hermes_economy.command(name="minbalance")
    async def economy_minbalance(self, ctx: commands.Context, credits: int) -> None:
        """Set minimum balance required before sending a message to Hermes."""
        if not await self._require_economy_manager(ctx):
            return
        if credits < 0:
            await ctx.send("Minimum balance must be `0` or higher.")
            return
        await self._set_econ_value(ctx, "min_balance", int(credits))
        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        await ctx.send(f"Minimum required balance set to **{credits:,} {currency}**.")

    @GuildCommands.hermes_economy.command(name="notify")
    async def economy_notify(self, ctx: commands.Context, mode: str) -> None:
        """Set user charge notification style (``off``, ``reply``, ``reaction``, ``dm``, or ``button``)."""
        if not await self._require_economy_manager(ctx):
            return
        parsed = mode.strip().lower()
        if parsed not in VALID_NOTIFY_MODES:
            await ctx.send("Invalid notify mode. Choose `off`, `reply`, `reaction`, `dm`, or `button`.")
            return
        await self._set_econ_value(ctx, "notify_mode", parsed)
        if parsed == "dm":
            await ctx.send(
                "Economy notification mode set to `dm` "
                "(receipts and insufficient-balance details are sent via DM, falling back to `🪙` reaction if DMs are closed; public channels will not show user balances)."
            )
        elif parsed == "button":
            await ctx.send(
                "Economy notification mode set to `button` "
                "(channels show a compact **View receipt** button opening an \"Only you can see this\" ephemeral receipt locked to the charged user; public channels will not show user balances)."
            )
        else:
            await ctx.send(f"Economy notification mode set to `{parsed}`.")

    @GuildCommands.hermes_economy.command(name="mode")
    async def economy_mode(self, ctx: commands.Context, usage_mode: str) -> None:
        """Set usage metering mode (``auto``, ``webhook_only``, or ``estimate_only``)."""
        if not await self._require_economy_manager(ctx):
            return
        parsed = usage_mode.strip().lower()
        if parsed not in VALID_USAGE_MODES:
            await ctx.send("Invalid usage mode. Choose `auto`, `webhook_only`, or `estimate_only`.")
            return
        await self._set_econ_value(ctx, "usage_mode", parsed)
        await ctx.send(f"Economy usage metering mode set to `{parsed}`.")

    @GuildCommands.hermes_economy.command(name="rounding")
    async def economy_rounding(self, ctx: commands.Context, mode: str) -> None:
        """Set credit rounding mode (``ceil``, ``round``, or ``floor``)."""
        if not await self._require_economy_manager(ctx):
            return
        parsed = mode.strip().lower()
        if parsed not in VALID_ROUNDING_MODES:
            await ctx.send("Invalid rounding mode. Choose `ceil`, `round`, or `floor`.")
            return
        await self._set_econ_value(ctx, "rounding", parsed)
        await ctx.send(f"Economy credit rounding set to `{parsed}`.")

    @GuildCommands.hermes_economy.command(name="exemptowners")
    async def economy_exemptowners(self, ctx: commands.Context, state: str) -> None:
        """Toggle whether bot owners bypass Economy billing (``on``/``off``)."""
        if not await self._require_economy_manager(ctx):
            return
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Invalid boolean. Use `on` or `off`.")
            return
        await self._set_econ_value(ctx, "exempt_owners", parsed)
        label = "exempt from billing" if parsed else "billed normally"
        await ctx.send(f"Bot owners are now **{label}**.")

    @GuildCommands.hermes_economy.command(name="freecommands")
    async def economy_freecommands(self, ctx: commands.Context, state: str) -> None:
        """Toggle whether control commands (``/status``, ``/usage``, ``/new``) are free (``on``/``off``)."""
        if not await self._require_economy_manager(ctx):
            return
        parsed = _parse_bool_arg(state)
        if parsed is None:
            await ctx.send("Invalid boolean. Use `on` or `off`.")
            return
        await self._set_econ_value(ctx, "charge_free_commands", not parsed)
        label = "free" if parsed else "billed"
        await ctx.send(f"Hermes control commands are now **{label}**.")

    @GuildCommands.hermes_economy.command(name="exemptuser")
    async def economy_exemptuser(self, ctx: commands.Context, user: discord.User) -> None:
        """Exempt ``user`` from Hermes Economy billing."""
        if not await self._require_economy_manager(ctx):
            return
        target, guild_id, prefix, _ = self._econ_scope_target(ctx)
        added = await _add_channel_id(getattr(target, f"{prefix}exempt_users"), user.id)
        await self._refresh_econ_scope(guild_id)
        if added:
            await ctx.send(f"Added {user.mention} (`{user.id}`) to Economy exemptions.")
        else:
            await ctx.send(f"{user.mention} is already exempt.")

    @GuildCommands.hermes_economy.command(name="unexemptuser")
    async def economy_unexemptuser(self, ctx: commands.Context, user: discord.User) -> None:
        """Remove ``user`` from Hermes Economy billing exemptions."""
        if not await self._require_economy_manager(ctx):
            return
        target, guild_id, prefix, _ = self._econ_scope_target(ctx)
        removed = await _remove_channel_id(getattr(target, f"{prefix}exempt_users"), user.id)
        await self._refresh_econ_scope(guild_id)
        if removed:
            await ctx.send(f"Removed {user.mention} from Economy exemptions.")
        else:
            await ctx.send(f"{user.mention} was not in Economy exemptions.")

    @GuildCommands.hermes_economy.command(name="exemptrole")
    @commands.guild_only()
    async def economy_exemptrole(self, ctx: commands.Context, role: discord.Role) -> None:
        """Exempt members with ``role`` from Hermes Economy billing in this server."""
        if not await self._require_economy_manager(ctx):
            return
        added = await _add_channel_id(self.config.guild(ctx.guild).economy_exempt_roles, role.id)
        await self.refresh_guild_economy_policy(ctx.guild.id)
        if added:
            await ctx.send(f"Role **{role.name}** is now exempt from Hermes Economy billing.")
        else:
            await ctx.send(f"Role **{role.name}** is already exempt.")

    @GuildCommands.hermes_economy.command(name="unexemptrole")
    @commands.guild_only()
    async def economy_unexemptrole(self, ctx: commands.Context, role: discord.Role) -> None:
        """Remove ``role`` from Hermes Economy billing exemptions."""
        if not await self._require_economy_manager(ctx):
            return
        removed = await _remove_channel_id(self.config.guild(ctx.guild).economy_exempt_roles, role.id)
        await self.refresh_guild_economy_policy(ctx.guild.id)
        if removed:
            await ctx.send(f"Removed role **{role.name}** from Economy exemptions.")
        else:
            await ctx.send(f"Role **{role.name}** was not in Economy exemptions.")

    @GuildCommands.hermes_economy.command(name="usage")
    async def economy_usage(
        self,
        ctx: commands.Context,
        member: Optional[discord.Member] = None,
    ) -> None:
        """Show Hermes usage and Economy spend for yourself (or ``member``)."""
        if ctx.guild is None:
            if member is not None:
                await ctx.send("Specify a member inside a server.")
                return
            uconf = self.config.user(ctx.author)
            data = await uconf.all()
            is_global = bool(await bank.is_global())
            balance_text = "Unavailable (Red Bank is per-server)"
            if is_global:
                currency = str(await bank.get_currency_name(None) or "credits")
                bal = int(await bank.get_balance(ctx.author))
                balance_text = f"**{bal:,} {currency}**"
            embed = discord.Embed(
                title=f"Hermes DM Usage — {ctx.author.display_name}",
                color=await ctx.embed_colour(),
            )
            embed.add_field(name="Bank Balance", value=balance_text, inline=True)
            embed.add_field(name="Billed Turns", value=f"{int(data.get('dm_turns', 0)):,}", inline=True)
            embed.add_field(
                name="Total Credits Spent",
                value=f"{int(data.get('dm_credits_spent', 0)):,}",
                inline=True,
            )
            embed.add_field(
                name="Tokens (In / Out / Cached)",
                value=(
                    f"{int(data.get('dm_input_tokens', 0)):,} / "
                    f"{int(data.get('dm_output_tokens', 0)):,} / "
                    f"{int(data.get('dm_cache_read_tokens', 0)):,}"
                ),
                inline=True,
            )
            embed.add_field(name="API Calls", value=f"{int(data.get('dm_api_calls', 0)):,}", inline=True)
            await ctx.send(embed=embed)
            return

        target = member or ctx.author
        if target.id != ctx.author.id:
            if not await self._require_economy_manager(ctx):
                return

        mconf = self.config.member(target)
        mdata = await mconf.all()
        gdata = await self.config.guild(ctx.guild).all()
        currency = str(await bank.get_currency_name(ctx.guild) or "credits")
        bal = int(await bank.get_balance(target))

        embed = discord.Embed(
            title=f"Hermes Usage — {target.display_name}",
            color=await ctx.embed_colour(),
        )
        embed.add_field(name="Bank Balance", value=f"**{bal:,} {currency}**", inline=True)
        embed.add_field(name="Billed Turns", value=f"{int(mdata.get('turns', 0)):,}", inline=True)
        embed.add_field(
            name="Credits Spent",
            value=f"{int(mdata.get('credits_spent', 0)):,} {currency}",
            inline=True,
        )
        embed.add_field(
            name="Tokens (In / Out / Cached)",
            value=(
                f"{int(mdata.get('input_tokens', 0)):,} / "
                f"{int(mdata.get('output_tokens', 0)):,} / "
                f"{int(mdata.get('cache_read_tokens', 0)):,}"
            ),
            inline=True,
        )
        embed.add_field(name="API Calls", value=f"{int(mdata.get('api_calls', 0)):,}", inline=True)
        embed.add_field(
            name="Server Totals",
            value=(
                f"Turns: `{int(gdata.get('economy_total_turns', 0)):,}` | "
                f"Credits: `{int(gdata.get('economy_total_credits', 0)):,}` | "
                f"API calls: `{int(gdata.get('economy_total_api_calls', 0)):,}`"
            ),
            inline=False,
        )
        await ctx.send(embed=embed)

    @GuildCommands.hermes_economy.command(name="resetstats")
    async def economy_resetstats(
        self,
        ctx: commands.Context,
        member: Optional[discord.Member] = None,
    ) -> None:
        """Reset Hermes Economy spend/token statistics for a member or this server."""
        if not await self._require_economy_manager(ctx):
            return

        if ctx.guild is None:
            if member is not None:
                await ctx.send("Specify a member inside a server.")
                return
            uconf = self.config.user(ctx.author)
            for attr in (
                "dm_turns",
                "dm_credits_spent",
                "dm_input_tokens",
                "dm_output_tokens",
                "dm_cache_read_tokens",
                "dm_api_calls",
                "dm_last_charged_at",
            ):
                await getattr(uconf, attr).set(0)
            await ctx.send("Reset your DM Hermes Economy usage statistics.")
            return

        if member is not None:
            await self.config.member(member).clear()
            await ctx.send(f"Reset Hermes Economy usage statistics for {member.mention}.")
            return

        gconf = self.config.guild(ctx.guild)
        for attr in (
            "economy_total_turns",
            "economy_total_credits",
            "economy_total_input_tokens",
            "economy_total_output_tokens",
            "economy_total_cache_read_tokens",
            "economy_total_api_calls",
        ):
            await getattr(gconf, attr).set(0)
        all_members = await self.config.all_members(ctx.guild)
        for uid in list(all_members.keys()):
            await self.config.member_from_ids(ctx.guild.id, uid).clear()
        await ctx.send(f"Reset all Hermes Economy usage statistics in **{ctx.guild.name}**.")

    @GuildCommands.hermes_economy.command(name="guide")
    @commands.is_owner()
    async def economy_guide(self, ctx: commands.Context) -> None:
        """Show how to configure exact token metering in Hermes ``config.yaml``."""
        raw_host = str(await self.config.relay_host() or "127.0.0.1").strip()
        host = "127.0.0.1" if raw_host in ("0.0.0.0", "::", "") else raw_host
        port = int(await self.config.relay_port())
        url = f"http://{host}:{port}/relay/usage"

        guide_text = (
            "**Exact Hermes Token Metering Setup (`hooks.outbound`)**\n"
            "By default (`mode = auto`), Economy billing estimates token usage from Relay message lengths "
            "and automatically upgrades to **exact provider token counts** (including cached reads) "
            "once Hermes outbound webhooks point at `/relay/usage`.\n\n"
            "Add this to `~/.hermes/config.yaml` (using `GATEWAY_RELAY_SECRET`):\n"
            "```yaml\n"
            "hooks:\n"
            "  outbound:\n"
            "    - name: redbot-economy\n"
            f"      url: {url}\n"
            "      secret_env: GATEWAY_RELAY_SECRET\n"
            "      events:\n"
            "        - post_gateway_admission\n"
            "        - pre_llm_call\n"
            "        - post_api_request\n"
            "        - post_llm_call\n"
            "      timeout: 5\n"
            "```\n"
            "For any secondary multiplexed profile (`~/.hermes/profiles/<name>/config.yaml`), add the same "
            "block with `secret_env: REDBOT_MCP_SECRET` (or `GATEWAY_RELAY_SECRET`), then run:\n"
            "`systemctl --user restart hermes-gateway.service`"
        )
        await ctx.send(guide_text)
