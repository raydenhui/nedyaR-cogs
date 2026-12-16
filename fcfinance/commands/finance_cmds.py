from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Optional

import aiohttp
import discord
from redbot.core import commands

from ..abc import MixinMeta
from ..embeds import to_discord_embed
from ..formatting import (
    build_audit_embed,
    build_discord_link_embed,
    build_discord_profile_embed,
    build_log_confirmation_embed,
    build_members_embed,
    build_overview_embed,
    build_recent_embed,
    build_resources_embed,
    build_stock_update_embed,
    build_submarines_embed,
    build_submission_created_embed,
    build_submissions_embed,
)
from ..models import (
    TransactionInput,
    normalize_category,
    normalize_date_iso,
    parse_gil,
    parse_loan_tail,
    parse_submit_tail,
)
from .slash_cmds import SubmissionReviewView
from ..server_api import CompanyLedgerServerClient, ServerApiError, ServerNotConfiguredError

log = logging.getLogger("red.nedyar.fcfinance")


class FinanceCommands(MixinMeta):
    """Guild query, audit, and transaction logging commands for FCFinance."""

    async def _require_server(
        self, ctx: commands.Context
    ) -> Optional[tuple[CompanyLedgerServerClient, str]]:
        client, server_url = await self.get_guild_server_client(ctx.guild)
        if not client or not client.is_configured or not server_url:
            await ctx.send(
                "CompanyLedger-Server is not configured for this server yet. "
                "Ask an admin to run `[p]fcfinance config server <url> <api_key>`."
            )
            return None
        return client, server_url

    async def _send_api_error(self, ctx: commands.Context, exc: Exception) -> None:
        if isinstance(exc, ServerNotConfiguredError):
            await ctx.send(str(exc))
        elif isinstance(exc, ServerApiError):
            await ctx.send(f"CompanyLedger-Server API error: {exc}")
        elif isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError)):
            await ctx.send(f"Network error contacting CompanyLedger-Server: {exc}")
        else:
            log.exception("Unexpected error in fcfinance command", exc_info=exc)
            await ctx.send(f"Unexpected error: {exc}")

    @commands.group(name="fcfinance", aliases=["fcf"], invoke_without_command=True)
    @commands.guild_only()
    async def fcfinance(self, ctx: commands.Context):
        """View and log FFXIV Free Company finances synced with CompanyLedger-Server."""
        await self.fc_status(ctx)

    @fcfinance.command(name="status", aliases=["overview"])
    @commands.guild_only()
    async def fc_status(self, ctx: commands.Context):
        """Show current treasury KPIs, chest balance, and latest audit status."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                overview, fc_name = await client.fetch_overview()
                spec = build_overview_embed(
                    overview, fc_name=fc_name, dashboard_url=server_url
                )
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="members", aliases=["loans"])
    @commands.guild_only()
    async def fc_members(self, ctx: commands.Context):
        """Show member deposit shares, totals, and active loans."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                total, members, active_loans = await client.fetch_members()
                spec = build_members_embed(
                    total, members, active_loans, dashboard_url=server_url
                )
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="subs", aliases=["submarines", "fleet"])
    @commands.guild_only()
    async def fc_subs(self, ctx: commands.Context):
        """Show submersible ROI, 4-sub fleet roster, and MRM / Ceruleum stock."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                fleet = await client.fetch_submarines()
                spec = build_submarines_embed(fleet, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="stock", aliases=["consumables"])
    @commands.guild_only()
    async def fc_stock(
        self,
        ctx: commands.Context,
        mrm_delta: int = 0,
        ceruleum_delta: int = 0,
        expense_gil: str = "0",
    ):
        """Show or adjust workshop consumables (`[p]fcf stock` or `[p]fcf stock +100 -20 250k`)."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        if mrm_delta == 0 and ceruleum_delta == 0:
            await self.fc_subs(ctx)
            return

        if not await self.can_log_finance(ctx):
            await ctx.send("You do not have permission to update workshop stock.")
            return

        try:
            exp = parse_gil(expense_gil)
            if exp < 0:
                raise ValueError("Expense amount cannot be negative.")
        except ValueError as exc:
            await ctx.send(str(exc))
            return

        async with ctx.typing():
            try:
                actor = await self.resolve_actor_name(ctx.guild, ctx.author)
                resp = await client.update_stock(
                    delta_mrm=mrm_delta,
                    delta_ceruleum=ceruleum_delta,
                    expense_gil=exp,
                    captured_by=actor,
                )
                spec = build_stock_update_embed(resp, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="resources", aliases=["watchlist"])
    @commands.guild_only()
    async def fc_resources(self, ctx: commands.Context):
        """Show tracked FC Chest resource watchlist items."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                items = await client.fetch_resources()
                spec = build_resources_embed(items, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="pending", aliases=["submissions"])
    @commands.guild_only()
    async def fc_pending(self, ctx: commands.Context):
        """List pending member submissions with 1-click approval buttons."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                items = await client.fetch_submissions(status="pending")
                spec = build_submissions_embed(items, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        if items and await self.can_log_finance(ctx):
            await ctx.send(embed=to_discord_embed(spec), view=SubmissionReviewView(self, items))
        else:
            await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="recent", aliases=["ledger"])
    @commands.guild_only()
    async def fc_recent(self, ctx: commands.Context, count: int = 10):
        """Show the most recent Ledger transactions (1-25, default 10)."""
        count = max(1, min(25, count))
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                entries = await client.fetch_ledger()
                spec = build_recent_embed(entries, count, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="web", aliases=["dashboard", "url"])
    @commands.guild_only()
    async def fc_web(self, ctx: commands.Context):
        """Show the link to this server's CompanyLedger-Server Web UI."""
        server_url = await self.config.guild(ctx.guild).server_url()
        if not server_url:
            await ctx.send("No CompanyLedger-Server URL is configured for this server yet.")
            return
        await ctx.send(f"**CompanyLedger-Server Web UI:** {server_url}")

    @fcfinance.command(name="link")
    @commands.guild_only()
    async def fc_link(self, ctx: commands.Context, code: str):
        """Bind your Discord account to your CompanyLedger-Server profile using a one-time code."""
        with contextlib.suppress(discord.Forbidden, discord.HTTPException):
            await ctx.message.delete()
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                profile = await client.claim_discord_link(
                    code, str(ctx.author.id), ctx.author.name
                )
                self.invalidate_bound_profile(ctx.guild.id, ctx.author.id)
                spec = build_discord_link_embed(profile, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="unlink")
    @commands.guild_only()
    async def fc_unlink(self, ctx: commands.Context):
        """Unbind your Discord account from CompanyLedger-Server."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, _ = ctx_server

        async with ctx.typing():
            try:
                await client.unlink_discord(str(ctx.author.id))
                self.invalidate_bound_profile(ctx.guild.id, ctx.author.id)
            except ServerApiError as exc:
                if exc.status_code == 404:
                    await ctx.send(
                        "Your Discord account is not currently linked to any CompanyLedger profile."
                    )
                    return
                await self._send_api_error(ctx, exc)
                return
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send("Unlinked your Discord account from `CompanyLedger-Server`.")

    @fcfinance.command(name="me", aliases=["profile"])
    @commands.guild_only()
    async def fc_me(self, ctx: commands.Context):
        """Show your linked CompanyLedger character, deposits, loans, and pending proposals."""
        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        _, server_url = ctx_server

        async with ctx.typing():
            profile = await self.get_bound_profile(
                ctx.guild, ctx.author, force_refresh=True
            )

        if not profile or not profile.bound:
            await ctx.send(
                "Your Discord account is not linked yet.\n"
                f"1. Sign in to **CompanyLedger-Server** ({server_url})\n"
                "2. Open **Account -> Generate Link Code**\n"
                "3. Run `[p]fcf link <code>` or `/fc link <code>`"
            )
            return

        spec = build_discord_profile_embed(profile, dashboard_url=server_url)
        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="submit", aliases=["propose"])
    @commands.guild_only()
    async def fc_submit(
        self,
        ctx: commands.Context,
        kind: str,
        amount: str,
        *,
        tail: str = "",
    ):
        """Submit a member proposal for officer approval using your bound profile.

        Examples:
        `[p]fcf submit deposit 500k Monthly dues`
        `[p]fcf submit expense mrm 150k Restocked tanks`
        """
        norm_kind = kind.strip().lower()
        if norm_kind not in ("deposit", "withdraw", "withdrawal", "income", "expense", "loan", "repay", "repayment"):
            await ctx.send(
                "Kind must be one of `deposit`, `withdraw`, `income`, `expense`, `loan`, or `repay`."
            )
            return
        try:
            parsed_amount = parse_gil(amount)
            cat, no_interest_days, details = parse_submit_tail(norm_kind, tail)
            tx = TransactionInput(
                kind=norm_kind,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                category=cat,
                no_interest_days=no_interest_days,
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return

        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                saved = await client.create_discord_submission(str(ctx.author.id), tx)
                spec = build_submission_created_embed(saved, dashboard_url=server_url)
            except ServerApiError as exc:
                if exc.status_code == 404:
                    await ctx.send(
                        "Bind your Discord account first: open Web UI **Account -> Generate Link Code**, "
                        "then run `[p]fcf link <code>` or `/fc link <code>`."
                    )
                    return
                await self._send_api_error(ctx, exc)
                return
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="audit")
    @commands.guild_only()
    async def fc_audit(
        self,
        ctx: commands.Context,
        actual_gil: str,
        *,
        notes: str = "",
    ):
        """Record an in-game Company Chest Gil audit.

        Examples:
        `[p]fcfinance audit 12500000`
        `[p]fcfinance audit 12.5m Checked in Shirogane`
        """
        if not await self.can_log_finance(ctx):
            await ctx.send("You do not have permission to record audits or log transactions.")
            return

        try:
            amount = parse_gil(actual_gil)
        except ValueError as exc:
            await ctx.send(str(exc))
            return

        if amount < 0:
            await ctx.send("Actual chest Gil cannot be negative.")
            return

        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                auditor = await self.resolve_actor_name(ctx.guild, ctx.author)
                result = await client.record_chest_audit(
                    actual_gil=amount,
                    audited_by=auditor,
                    notes=notes,
                )
                spec = build_audit_embed(result, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.group(name="log")
    @commands.guild_only()
    async def fc_log(self, ctx: commands.Context):
        """Log a transaction to CompanyLedger-Server.

        Quote multi-word names or categories in Discord commands, for example:
        `[p]fcf log deposit "Tataru Taru" 1m Monthly dues`
        `[p]fcf log income sub 450k Workshop salvage`
        """

    async def _submit_transaction(
        self, ctx: commands.Context, tx: TransactionInput
    ) -> None:
        if not await self.can_log_finance(ctx):
            await ctx.send("You do not have permission to log FC transactions.")
            return

        ctx_server = await self._require_server(ctx)
        if ctx_server is None:
            return
        client, server_url = ctx_server

        async with ctx.typing():
            try:
                actor = await self.resolve_actor_name(ctx.guild, ctx.author)
                await client.append_transaction(tx, created_by=actor)
                spec = build_log_confirmation_embed(tx, dashboard_url=server_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fc_log.command(name="deposit")
    @commands.guild_only()
    async def fc_log_deposit(
        self,
        ctx: commands.Context,
        member: str,
        amount: str,
        *,
        details: str = "",
    ):
        """Log a member deposit. Quote multi-word names: `"Tataru Taru"`."""
        try:
            parsed_amount = parse_gil(amount)
            tx = TransactionInput(
                kind="deposit",
                member=member,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)

    @fc_log.command(name="withdraw", aliases=["withdrawal"])
    @commands.guild_only()
    async def fc_log_withdraw(
        self,
        ctx: commands.Context,
        member: str,
        amount: str,
        *,
        details: str = "",
    ):
        """Withdraw from a member's deposited FC bank balance. Quote multi-word names."""
        try:
            parsed_amount = parse_gil(amount)
            tx = TransactionInput(
                kind="withdrawal",
                member=member,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)

    @fc_log.command(name="income")
    @commands.guild_only()
    async def fc_log_income(
        self,
        ctx: commands.Context,
        category: str,
        amount: str,
        *,
        details: str = "",
    ):
        """Log FC income. Category aliases: `sub`, `mb`, `others`."""
        try:
            parsed_amount = parse_gil(amount)
            canonical = normalize_category(category, "income")
            tx = TransactionInput(
                kind="income",
                category=canonical,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)

    @fc_log.command(name="expense")
    @commands.guild_only()
    async def fc_log_expense(
        self,
        ctx: commands.Context,
        category: str,
        amount: str,
        *,
        details: str = "",
    ):
        """Log an FC expense. Aliases: `sub`, `housing`, `consumables`, `fund`, `others`."""
        try:
            parsed_amount = parse_gil(amount)
            canonical = normalize_category(category, "expense")
            tx = TransactionInput(
                kind="expense",
                category=canonical,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)

    @fc_log.command(name="loan")
    @commands.guild_only()
    async def fc_log_loan(
        self,
        ctx: commands.Context,
        member: str,
        amount: str,
        *,
        tail: str = "",
    ):
        """Log a member loan: `[p]fcf log loan "Urianger Augurelt" 1m [no_interest_days] [details]`."""
        try:
            parsed_amount = parse_gil(amount)
            days, details = parse_loan_tail(tail)
            tx = TransactionInput(
                kind="loan",
                member=member,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                no_interest_days=days,
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)

    @fc_log.command(name="repay", aliases=["repayment"])
    @commands.guild_only()
    async def fc_log_repay(
        self,
        ctx: commands.Context,
        member: str,
        amount: str,
        *,
        details: str = "",
    ):
        """Log a member loan repayment."""
        try:
            parsed_amount = parse_gil(amount)
            tx = TransactionInput(
                kind="repay",
                member=member,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                details=details,
            )
        except ValueError as exc:
            await ctx.send(str(exc))
            return
        await self._submit_transaction(ctx, tx)
