"""Discord ``/fc`` application command group (12 subcommands, <= Discord's 25 cap)."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Optional

import aiohttp
import discord
from redbot.core import app_commands

from ..embeds import to_discord_embed
from ..formatting import (
    build_audit_embed,
    build_log_confirmation_embed,
    build_members_embed,
    build_overview_embed,
    build_recent_embed,
    build_resources_embed,
    build_stock_update_embed,
    build_submarines_embed,
    build_submissions_embed,
)
from ..models import (
    EXPENSE_CATEGORIES,
    INCOME_CATEGORIES,
    PendingSubmissionItem,
    TransactionInput,
    format_gil,
    normalize_category,
    normalize_date_iso,
    parse_duration_minutes,
    parse_gil,
)
from ..server_api import CompanyLedgerServerClient, ServerApiError, ServerNotConfiguredError

if TYPE_CHECKING:
    from ..fcfinance import FCFinance

log = logging.getLogger("red.nedyar.fcfinance")


class SubmissionReviewView(discord.ui.View):
    """Interactive Approve / Reject buttons for pending member submissions."""

    def __init__(
        self,
        cog: FCFinance,
        submissions: list[PendingSubmissionItem],
        *,
        timeout: float = 900.0,
    ):
        super().__init__(timeout=timeout)
        self._cog = cog
        for sub in submissions[:4]:
            app_btn = discord.ui.Button(
                label=f"Approve #{sub.id}",
                style=discord.ButtonStyle.success,
                custom_id=f"fcf_approve_{sub.id}",
            )
            rej_btn = discord.ui.Button(
                label=f"Reject #{sub.id}",
                style=discord.ButtonStyle.danger,
                custom_id=f"fcf_reject_{sub.id}",
            )

            async def _on_approve(
                interaction: discord.Interaction, sub_id: int = sub.id, a_btn=app_btn, r_btn=rej_btn
            ) -> None:
                await self._handle_review(interaction, sub_id, approve=True, pair=(a_btn, r_btn))

            async def _on_reject(
                interaction: discord.Interaction, sub_id: int = sub.id, a_btn=app_btn, r_btn=rej_btn
            ) -> None:
                await self._handle_review(interaction, sub_id, approve=False, pair=(a_btn, r_btn))

            app_btn.callback = _on_approve
            rej_btn.callback = _on_reject
            self.add_item(app_btn)
            self.add_item(rej_btn)

    async def _handle_review(
        self,
        interaction: discord.Interaction,
        sub_id: int,
        *,
        approve: bool,
        pair: tuple[discord.ui.Button, discord.ui.Button],
    ) -> None:
        if not await self._cog.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "Only FC officers or server admins can approve or reject submissions.",
                ephemeral=True,
            )
            return

        client, _ = await self._cog.get_guild_server_client(interaction.guild)
        if not client or not client.is_configured:
            await interaction.response.send_message(
                "CompanyLedger-Server is not configured for this server.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            if approve:
                await client.approve_submission(sub_id)
                verdict = f"Approved submission **#{sub_id}** and posted to ledger (by {interaction.user.display_name})."
            else:
                await client.reject_submission(
                    sub_id, review_note=f"Rejected via Discord by {interaction.user.display_name}"
                )
                verdict = f"Rejected submission **#{sub_id}** (by {interaction.user.display_name})."
        except (ServerApiError, ServerNotConfiguredError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            await interaction.followup.send(f"Failed to update submission #{sub_id}: {exc}", ephemeral=True)
            return

        for btn in pair:
            btn.disabled = True
        try:
            if interaction.message is not None:
                await interaction.message.edit(view=self)
        except (discord.Forbidden, discord.HTTPException):
            pass
        await interaction.followup.send(verdict, ephemeral=False)


class SlashCommands:
    """Single ``/fc`` slash command group backed by CompanyLedger-Server."""

    fc_slash = app_commands.Group(
        name="fc",
        description="FFXIV Free Company treasury & workshop",
    )

    async def _slash_require_server(
        self, interaction: discord.Interaction
    ) -> Optional[tuple[CompanyLedgerServerClient, str]]:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Use `/fc` commands inside a Discord server channel.", ephemeral=True
            )
            return None
        client, server_url = await self.get_guild_server_client(interaction.guild)
        if not client or not client.is_configured or not server_url:
            await interaction.response.send_message(
                "CompanyLedger-Server is not configured yet. Ask an admin to run `[p]fcfinance config server <url> <api_key>`.",
                ephemeral=True,
            )
            return None
        return client, server_url

    async def _slash_send_error(self, interaction: discord.Interaction, exc: Exception) -> None:
        if isinstance(exc, ServerNotConfiguredError):
            msg = str(exc)
        elif isinstance(exc, ServerApiError):
            msg = f"CompanyLedger-Server API error: {exc}"
        elif isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError)):
            msg = f"Network error contacting CompanyLedger-Server: {exc}"
        else:
            log.exception("Unexpected error in /fc command", exc_info=exc)
            msg = f"Unexpected error: {exc}"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @fc_slash.command(name="overview", description="Show FC treasury balance, KPIs, goal progress & latest check")
    async def slash_overview(self, interaction: discord.Interaction) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        await interaction.response.defer()
        try:
            overview, fc_name = await client.fetch_overview()
            spec = build_overview_embed(overview, fc_name=fc_name, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="ledger", description="Show recent Free Company ledger transactions")
    @app_commands.describe(count="Number of recent transactions (1-25)")
    async def slash_ledger(
        self,
        interaction: discord.Interaction,
        count: app_commands.Range[int, 1, 25] = 10,
    ) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        await interaction.response.defer()
        try:
            entries = await client.fetch_ledger()
            spec = build_recent_embed(entries, count, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    async def _category_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        kind = str(getattr(interaction.namespace, "kind", "") or "").lower()
        pool = INCOME_CATEGORIES if kind == "income" else EXPENSE_CATEGORIES if kind == "expense" else tuple(dict.fromkeys(INCOME_CATEGORIES + EXPENSE_CATEGORIES))
        cur = current.strip().lower()
        return [
            app_commands.Choice(name=c, value=c)
            for c in pool
            if not cur or cur in c.lower()
        ][:25]

    @fc_slash.command(name="log", description="Log a ledger transaction (supports 450k, 1.5m shorthand)")
    @app_commands.describe(
        kind="Transaction type",
        amount="Amount in Gil (e.g. 450k, 1.5m)",
        category="Category for income/expense",
        member="Character name for deposit/loan/repayment",
        details="Optional notes",
        no_interest_days="Grace days before overdue interest (loans only)",
    )
    @app_commands.choices(
        kind=[
            app_commands.Choice(name="Deposit", value="deposit"),
            app_commands.Choice(name="Income", value="income"),
            app_commands.Choice(name="Expense", value="expense"),
            app_commands.Choice(name="Loan", value="loan"),
            app_commands.Choice(name="Repayment", value="repay"),
        ]
    )
    @app_commands.autocomplete(category=_category_autocomplete)
    async def slash_log(
        self,
        interaction: discord.Interaction,
        kind: str,
        amount: str,
        category: str = "",
        member: str = "",
        details: str = "",
        no_interest_days: app_commands.Range[int, 0, 365] = 14,
    ) -> None:
        if not await self.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "You do not have permission to log FC transactions.", ephemeral=True
            )
            return
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv

        try:
            parsed_amount = parse_gil(amount)
            canonical_cat = normalize_category(category or "Others", kind) if kind in ("income", "expense") else ""
            if kind in ("deposit", "loan", "repay") and not member.strip():
                raise ValueError("Member name is required for deposit, loan, or repayment.")
            tx = TransactionInput(
                kind=kind,
                amount=parsed_amount,
                date_str=normalize_date_iso(),
                member=member.strip(),
                category=canonical_cat,
                no_interest_days=no_interest_days if kind == "loan" else 0,
                details=details.strip(),
            )
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await client.append_transaction(tx)
            spec = build_log_confirmation_embed(tx, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="audit", description="Record an in-game Company Chest Gil verification")
    @app_commands.describe(actual_gil="Actual chest Gil observed (e.g. 12.5m)", notes="Optional note")
    async def slash_audit(
        self, interaction: discord.Interaction, actual_gil: str, notes: str = ""
    ) -> None:
        if not await self.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "You do not have permission to record chest audits.", ephemeral=True
            )
            return
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        try:
            amount = parse_gil(actual_gil)
            if amount < 0:
                raise ValueError("Actual chest Gil cannot be negative.")
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            result = await client.record_chest_audit(
                actual_gil=amount,
                audited_by=interaction.user.display_name,
                notes=notes,
            )
            spec = build_audit_embed(result, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="subs", description="Show 4-submarine fleet timers, ROI, and MRM / Ceruleum stock")
    async def slash_subs(self, interaction: discord.Interaction) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        await interaction.response.defer()
        try:
            fleet = await client.fetch_submarines()
            spec = build_submarines_embed(fleet, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="sub-dispatch", description="Configure or dispatch a submarine slot (1-4)")
    @app_commands.describe(
        slot="Submarine slot (1-4)",
        name="Vessel name",
        duration="Timer (e.g. 18h, 24h30m, 1d12h, or 0 for idle)",
        route="Route code (e.g. OJ)",
        build="Parts build (e.g. S+S+U+C)",
        rank="Vessel rank",
        notes="Optional notes",
    )
    async def slash_sub_dispatch(
        self,
        interaction: discord.Interaction,
        slot: app_commands.Range[int, 1, 4],
        name: str,
        duration: str = "0",
        route: str = "-",
        build: str = "-",
        rank: app_commands.Range[int, 0, 999] = 1,
        notes: str = "",
    ) -> None:
        if not await self.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "You do not have permission to edit submarines.", ephemeral=True
            )
            return
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        try:
            mins = parse_duration_minutes(duration)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await client.upsert_submarine_slot(
                slot,
                name=name,
                rank=rank,
                build_code=build,
                route_code=route,
                duration_minutes=mins,
                notes=notes,
            )
            fleet = await client.fetch_submarines()
            spec = build_submarines_embed(fleet, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="sub-return", description="Log a returned voyage, optionally record income & re-dispatch")
    @app_commands.describe(
        slot="Submarine slot (1-4)",
        salvage_gil="Salvaged accessory Gil (e.g. 450k)",
        route="Route code override",
        loot="Notable drops / notes",
        next_duration="Re-dispatch timer (e.g. 18h, or 0 to stay idle)",
        log_income="Also post salvage Gil as Treasury Income",
    )
    async def slash_sub_return(
        self,
        interaction: discord.Interaction,
        slot: app_commands.Range[int, 1, 4],
        salvage_gil: str = "0",
        route: str = "",
        loot: str = "",
        next_duration: str = "0",
        log_income: bool = True,
    ) -> None:
        if not await self.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "You do not have permission to log voyages.", ephemeral=True
            )
            return
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        try:
            sal = parse_gil(salvage_gil)
            if sal < 0:
                raise ValueError("Salvage amount cannot be negative.")
            next_mins = parse_duration_minutes(next_duration)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await client.record_manual_voyage(
                slot,
                route_code=route,
                salvage_gil=sal,
                loot_summary=loot,
                log_income=log_income,
                next_duration_minutes=next_mins,
            )
            fleet = await client.fetch_submarines()
            spec = build_submarines_embed(fleet, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(
            content=f"Logged voyage return for **Sub {slot}** ({format_gil(sal)} Gil).",
            embed=to_discord_embed(spec),
        )

    @fc_slash.command(name="stock", description="Update or adjust MRM, Ceruleum Tanks, and FC Credits")
    @app_commands.describe(
        delta_mrm="Adjust MRM by +/- delta",
        delta_ceruleum="Adjust Ceruleum by +/- delta",
        chest_mrm="Set Chest MRM explicitly",
        chest_ceruleum="Set Chest Ceruleum explicitly",
        fc_credits="Set FC Credits explicitly",
        expense_gil="Optional restock expense (e.g. 250k)",
    )
    async def slash_stock(
        self,
        interaction: discord.Interaction,
        delta_mrm: int = 0,
        delta_ceruleum: int = 0,
        chest_mrm: Optional[app_commands.Range[int, 0, 999999]] = None,
        chest_ceruleum: Optional[app_commands.Range[int, 0, 999999]] = None,
        fc_credits: Optional[app_commands.Range[int, 0, 999999999]] = None,
        expense_gil: str = "0",
    ) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv

        is_mutating = any(
            [
                delta_mrm != 0,
                delta_ceruleum != 0,
                chest_mrm is not None,
                chest_ceruleum is not None,
                fc_credits is not None,
            ]
        )
        if not is_mutating:
            await self.slash_subs.callback(self, interaction)
            return

        if not await self.can_log_member(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "You do not have permission to update workshop stock.", ephemeral=True
            )
            return

        try:
            exp = parse_gil(expense_gil)
            if exp < 0:
                raise ValueError("Expense amount cannot be negative.")
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.defer()
        try:
            resp = await client.update_stock(
                chest_mrm=chest_mrm,
                chest_ceruleum=chest_ceruleum,
                fc_credits=fc_credits,
                delta_mrm=delta_mrm,
                delta_ceruleum=delta_ceruleum,
                expense_gil=exp,
                captured_by=interaction.user.display_name,
            )
            spec = build_stock_update_embed(resp, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="resources", description="View or update FC Chest resource watchlist")
    @app_commands.describe(
        name="Optional item name to add/update",
        quantity="Current stock count (when adding/updating)",
        target="Target stock count",
        category="Resource category",
        unit="Unit (e.g. pcs)",
        chest_tab="Chest tab label",
    )
    async def slash_resources(
        self,
        interaction: discord.Interaction,
        name: str = "",
        quantity: Optional[app_commands.Range[int, 0, 999999]] = None,
        target: Optional[app_commands.Range[int, 0, 999999]] = None,
        category: str = "General",
        unit: str = "pcs",
        chest_tab: str = "",
    ) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv

        if name.strip():
            if not await self.can_log_member(interaction.guild, interaction.user):
                await interaction.response.send_message(
                    "You do not have permission to edit chest resources.", ephemeral=True
                )
                return
            await interaction.response.defer()
            try:
                await client.upsert_resource(
                    name=name,
                    category=category,
                    quantity=quantity if quantity is not None else 0,
                    target_quantity=target if target is not None else 0,
                    unit=unit,
                    chest_tab=chest_tab,
                )
                items = await client.fetch_resources()
                spec = build_resources_embed(items, dashboard_url=server_url)
            except Exception as exc:
                await self._slash_send_error(interaction, exc)
                return
            await interaction.followup.send(embed=to_discord_embed(spec))
            return

        await interaction.response.defer()
        try:
            items = await client.fetch_resources()
            spec = build_resources_embed(items, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="pending", description="List pending member submissions with 1-click Approve / Reject buttons")
    async def slash_pending(self, interaction: discord.Interaction) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        await interaction.response.defer()
        try:
            items = await client.fetch_submissions(status="pending")
            spec = build_submissions_embed(items, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        if items and await self.can_log_member(interaction.guild, interaction.user):
            view = SubmissionReviewView(self, items)
            await interaction.followup.send(embed=to_discord_embed(spec), view=view)
        else:
            await interaction.followup.send(embed=to_discord_embed(spec))

    @fc_slash.command(name="loans", description="Show active member loans and overdue compound interest")
    async def slash_loans(self, interaction: discord.Interaction) -> None:
        await self._send_members_or_loans(interaction)

    @fc_slash.command(name="members", description="Show FC member deposit shares and active loans")
    async def slash_members(self, interaction: discord.Interaction) -> None:
        await self._send_members_or_loans(interaction)

    async def _send_members_or_loans(self, interaction: discord.Interaction) -> None:
        srv = await self._slash_require_server(interaction)
        if not srv:
            return
        client, server_url = srv
        await interaction.response.defer()
        try:
            total, members, active_loans = await client.fetch_members()
            spec = build_members_embed(total, members, active_loans, dashboard_url=server_url)
        except Exception as exc:
            await self._slash_send_error(interaction, exc)
            return
        await interaction.followup.send(embed=to_discord_embed(spec))
