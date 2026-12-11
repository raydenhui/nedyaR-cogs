from __future__ import annotations

import asyncio
import logging
from typing import Optional

import aiohttp
import discord
from redbot.core import commands

from ..abc import MixinMeta
from ..api import SheetsApiError, SheetsNotConfiguredError
from ..auth import SheetsAuthError
from ..embeds import to_discord_embed
from ..formatting import (
    build_audit_embed,
    build_log_confirmation_embed,
    build_members_embed,
    build_overview_embed,
    build_recent_embed,
    build_submarines_embed,
)
from ..models import (
    TransactionInput,
    normalize_category,
    normalize_date_iso,
    parse_gil,
    parse_loan_tail,
)
from ..server_api import ServerApiError, ServerNotConfiguredError

log = logging.getLogger("red.nedyar.fcfinance")


class FinanceCommands(MixinMeta):
    """Guild query, audit, and transaction logging commands for FCFinance."""

    async def _require_backend(self, ctx: commands.Context) -> Optional[tuple]:
        backend = await self.get_guild_backend(ctx.guild)
        if backend == "server":
            client, server_url = await self.get_guild_server_client(ctx.guild)
            if not client or not client.is_configured or not server_url:
                await ctx.send(
                    "CompanyLedger-Server is selected, but URL or API key is missing. "
                    "Ask an admin to run `[p]fcfinance config server <url> <api_key>`."
                )
                return None
            return ("server", client, server_url)

        sheet_id = await self.get_guild_sheet_id(ctx.guild)
        if not sheet_id:
            await ctx.send(
                "No Google Sheet is configured for this server. "
                "Ask an admin to run `[p]fcfinance config sheet <spreadsheet_id_or_url>` "
                "or `[p]fcfinance config server <url> <api_key>`."
            )
            return None

        client = await self.get_client()
        if not client.is_authenticated:
            await ctx.send(
                "No Google Service Account key is configured. "
                "Ask the bot owner to run `[p]fcfinance setup serviceaccount`."
            )
            return None

        return ("sheets", client, sheet_id)

    async def _send_api_error(self, ctx: commands.Context, exc: Exception) -> None:
        if isinstance(exc, (SheetsNotConfiguredError, ServerNotConfiguredError)):
            await ctx.send(str(exc))
        elif isinstance(exc, SheetsAuthError):
            await ctx.send(f"Google authentication failed: {exc}")
        elif isinstance(exc, SheetsApiError):
            await ctx.send(f"Google Sheets API error: {exc}")
        elif isinstance(exc, ServerApiError):
            await ctx.send(f"CompanyLedger-Server API error: {exc}")
        elif isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError)):
            await ctx.send(f"Network error contacting backend: {exc}")
        else:
            log.exception("Unexpected error in fcfinance command", exc_info=exc)
            await ctx.send(f"Unexpected error: {exc}")

    @commands.group(name="fcfinance", aliases=["fcf"], invoke_without_command=True)
    @commands.guild_only()
    async def fcfinance(self, ctx: commands.Context):
        """View and log FFXIV Free Company finances synced with CompanyLedger-Server or Google Sheets."""
        await self.fc_status(ctx)

    @fcfinance.command(name="status", aliases=["overview"])
    @commands.guild_only()
    async def fc_status(self, ctx: commands.Context):
        """Show current treasury KPIs, chest balance, and latest audit status."""
        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend
        form_url = await self.config.guild(ctx.guild).form_url()

        async with ctx.typing():
            try:
                if backend == "server":
                    overview, fc_name = await client.fetch_overview()
                    spec = build_overview_embed(
                        overview, "", form_url=form_url, fc_name=fc_name, dashboard_url=target
                    )
                else:
                    overview = await client.fetch_overview(target)
                    spec = build_overview_embed(overview, target, form_url=form_url)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="members", aliases=["loans"])
    @commands.guild_only()
    async def fc_members(self, ctx: commands.Context):
        """Show member deposit shares, totals, and active loans."""
        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend

        async with ctx.typing():
            try:
                if backend == "server":
                    total, members, active_loans = await client.fetch_members()
                    spec = build_members_embed(
                        total, members, active_loans, "", fc_name="Free Company", dashboard_url=target
                    )
                else:
                    total, members, active_loans = await client.fetch_members(target)
                    spec = build_members_embed(total, members, active_loans, target)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="subs", aliases=["submarines", "fleet"])
    @commands.guild_only()
    async def fc_subs(self, ctx: commands.Context):
        """Show submersible ROI, 4-sub fleet roster, and MRM / Ceruleum stock."""
        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend

        async with ctx.typing():
            try:
                if backend == "server":
                    fleet = await client.fetch_submarines()
                    spec = build_submarines_embed(
                        fleet, "", fc_name="Free Company", dashboard_url=target
                    )
                else:
                    fleet = await client.fetch_submarines(target)
                    spec = build_submarines_embed(fleet, target)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="recent", aliases=["ledger"])
    @commands.guild_only()
    async def fc_recent(self, ctx: commands.Context, count: int = 10):
        """Show the most recent Ledger transactions (1-25, default 10)."""
        count = max(1, min(25, count))
        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend

        async with ctx.typing():
            try:
                if backend == "server":
                    entries = await client.fetch_ledger()
                    spec = build_recent_embed(
                        entries, count, "", fc_name="Free Company", dashboard_url=target
                    )
                else:
                    entries = await client.fetch_ledger(target)
                    spec = build_recent_embed(entries, count, target)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.command(name="form")
    @commands.guild_only()
    async def fc_form(self, ctx: commands.Context):
        """Show links to the self-hosted Web UI, Google Form portal, or Google Sheet."""
        guild_conf = self.config.guild(ctx.guild)
        server_url = await guild_conf.server_url()
        sheet_id = await guild_conf.spreadsheet_id()
        form_url = await guild_conf.form_url()

        lines = []
        if server_url:
            lines.append(f"**CompanyLedger-Server Web UI:** {server_url}")
        if form_url:
            lines.append(f"**Submission Form:** {form_url}")
        if sheet_id:
            lines.append(
                f"**Finance Sheet:** https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
            )
        if not lines:
            await ctx.send("No CompanyLedger-Server URL, Google Form URL, or Sheet ID is configured yet.")
            return
        await ctx.send("\n".join(lines))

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
        `[p]fcfinance audit 24814682`
        `[p]fcfinance audit 24.8m Checked in Shirogane`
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

        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend

        auditor = ctx.author.display_name
        async with ctx.typing():
            try:
                if backend == "server":
                    result = await client.record_chest_audit(
                        actual_gil=amount,
                        audited_by=auditor,
                        notes=notes,
                    )
                    spec = build_audit_embed(result, "", dashboard_url=target)
                else:
                    result = await client.record_chest_audit(
                        target,
                        actual_gil=amount,
                        audited_by=auditor,
                        notes=notes,
                    )
                    spec = build_audit_embed(result, target)
            except Exception as exc:
                await self._send_api_error(ctx, exc)
                return

        await ctx.send(embed=to_discord_embed(spec))

    @fcfinance.group(name="log")
    @commands.guild_only()
    async def fc_log(self, ctx: commands.Context):
        """Log a transaction to the active backend.

        Quote multi-word names or categories in Discord commands, for example:
        `[p]fcf log deposit "nedyaR Sol" 1m Monthly dues`
        `[p]fcf log income sub 450k Workshop salvage`
        """

    async def _submit_transaction(
        self, ctx: commands.Context, tx: TransactionInput
    ) -> None:
        if not await self.can_log_finance(ctx):
            await ctx.send("You do not have permission to log FC transactions.")
            return

        ctx_backend = await self._require_backend(ctx)
        if ctx_backend is None:
            return
        backend, client, target = ctx_backend

        async with ctx.typing():
            try:
                if backend == "server":
                    await client.append_transaction(tx)
                    spec = build_log_confirmation_embed(tx, "", dashboard_url=target)
                else:
                    await client.append_transaction(target, tx)
                    spec = build_log_confirmation_embed(tx, target)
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
        """Log a member deposit. Quote multi-word names: `"nedyaR Sol"`."""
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
        """Log a member loan: `[p]fcf log loan "Ando Ryuuu" 1m [no_interest_days] [details]`."""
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
