from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from .models import (
    AuditResult,
    ChestResourceItem,
    DiscordProfileBinding,
    LedgerEntry,
    MemberSummary,
    OverviewSnapshot,
    PendingSubmissionItem,
    SubmarineFleetSnapshot,
    SubmarineSlot,
    TransactionInput,
    format_gil,
)

COLOR_GREEN = 0x2ECC71
COLOR_RED = 0xE74C3C
COLOR_AMBER = 0xF39C12
COLOR_BLUE = 0x3498DB
COLOR_TEAL = 0x1ABC9C
COLOR_SLATE = 0x607D8B


@dataclass(frozen=True)
class EmbedFieldSpec:
    name: str
    value: str
    inline: bool = True


@dataclass(frozen=True)
class EmbedSpec:
    title: str
    description: str
    color: int
    fields: tuple[EmbedFieldSpec, ...] = ()
    footer: str = ""
    url: Optional[str] = None


def _tx_color(tx_type: str, details: str = "") -> int:
    t = tx_type.lower()
    if "deposit" in t or "income" in t:
        return COLOR_GREEN
    if "expense" in t:
        return COLOR_RED
    if "withdraw" in t:
        return COLOR_AMBER
    if "refund" in details.lower():
        return COLOR_TEAL
    return COLOR_SLATE


def build_overview_embed(
    overview: OverviewSnapshot,
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = []

    if overview.redacted:
        fields.append(
            EmbedFieldSpec(
                "Privacy",
                "Balances are restricted to FC officers.",
                False,
            )
        )
    else:
        member_label = (
            "Member Deposits" if overview.member_banking_enabled else "Member Donations"
        )
        fields.extend(
            [
                EmbedFieldSpec("Total Assets", f"{overview.total_assets} Gil", True),
                EmbedFieldSpec("Net Chest Balance", f"{overview.chest_balance} Gil", True),
                EmbedFieldSpec(member_label, f"{overview.member_deposits} Gil", True),
                EmbedFieldSpec("Operating Income", f"{overview.operating_income} Gil", True),
                EmbedFieldSpec("Operating Expense", f"{overview.operating_expense} Gil", True),
                EmbedFieldSpec("Net Operating", f"{overview.net_operating} Gil", True),
                EmbedFieldSpec("Housing & Sub Net", f"{overview.housing_sub_net} Gil", True),
            ]
        )

        if overview.audit_date or overview.actual_chest:
            audit_lines = []
            if overview.audit_date:
                audit_lines.append(f"**Date:** {overview.audit_date}")
            if overview.audited_by:
                audit_lines.append(f"**By:** {overview.audited_by}")
            if overview.actual_chest:
                audit_lines.append(f"**Actual:** {overview.actual_chest} Gil")
            if overview.audit_variance:
                audit_lines.append(f"**Variance:** {overview.audit_variance}")
            if overview.audit_status:
                audit_lines.append(f"**Status:** {overview.audit_status}")
            fields.append(
                EmbedFieldSpec("Latest Chest Audit", " · ".join(audit_lines), False)
            )

    if overview.budget_funds:
        for fund in overview.budget_funds[:4]:
            pct = float(fund.progress_percent or 0.0)
            if pct <= 0.0 and not overview.redacted and fund.target_gil > 0:
                pct = (fund.current_gil / fund.target_gil) * 100.0
            pct = max(0.0, min(100.0, pct))
            filled = int(round(pct / 10.0))
            bar = "█" * filled + "░" * (10 - filled)
            if overview.redacted:
                value = f"`{bar}` **{pct:.1f}%**"
            elif fund.target_gil > 0:
                value = (
                    f"`{bar}` **{pct:.1f}%** · "
                    f"{format_gil(fund.current_gil)} / {format_gil(fund.target_gil)} Gil"
                )
            else:
                value = f"{format_gil(fund.current_gil)} Gil"
            fields.append(EmbedFieldSpec(f"Goal: {fund.name}", value, False))
    elif not overview.redacted and overview.savings_goal_gil > 0:
        pct = max(0.0, min(100.0, (overview.chest_balance_raw / overview.savings_goal_gil) * 100.0))
        filled = int(round(pct / 10.0))
        bar = "█" * filled + "░" * (10 - filled)
        title = overview.savings_goal_name or "FC Savings Goal"
        fields.append(
            EmbedFieldSpec(
                f"Goal: {title}",
                f"`{bar}` **{pct:.1f}%** · {overview.chest_balance} / {format_gil(overview.savings_goal_gil)} Gil",
                False,
            )
        )

    if not overview.redacted and overview.pending_submissions > 0:
        fields.append(
            EmbedFieldSpec(
                "Pending Submissions",
                f"**{overview.pending_submissions}** member entry proposal(s) waiting for review (`/fc pending`)",
                False,
            )
        )

    return EmbedSpec(
        title=f"{fc_name} — Free Company Treasury",
        description=overview.metadata,
        color=COLOR_BLUE,
        fields=tuple(fields),
        footer=overview.reconciliation_summary or "Synced from CompanyLedger-Server",
        url=dashboard_url,
    )


def build_members_embed(
    total: Optional[MemberSummary],
    members: Sequence[MemberSummary],
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
    banking_enabled: bool = True,
    shares_enabled: bool = True,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = []

    if members:
        lines = []
        for m in members:
            if shares_enabled:
                line = f"**{m.name}** — {m.total_deposit} Gil ({m.share}, {m.deposit_count}x)"
            else:
                line = f"**{m.name}** — {m.total_deposit} Gil ({m.deposit_count}x)"
            if banking_enabled and m.withdrawn not in ("0", "", "-"):
                line += f" · Withdrawn: {m.withdrawn}"
            lines.append(line)
        fields.append(EmbedFieldSpec("Member Contributions", "\n".join(lines)[:1024], False))

    if total:
        label = "Net Deposits" if banking_enabled else "Total Donations"
        summary = f"{label}: **{total.total_deposit} Gil** ({total.deposit_count}x)"
        if banking_enabled and total.withdrawn not in ("0", "", "-"):
            summary += f" · Withdrawn: **{total.withdrawn} Gil**"
        fields.append(EmbedFieldSpec("Summary Totals", summary, False))

    description = (
        "Auto-synced member deposits, withdrawals, and shares."
        if banking_enabled
        else "Auto-synced member donations."
    )
    return EmbedSpec(
        title=f"{fc_name} — Members",
        description=description,
        color=COLOR_GREEN,
        fields=tuple(fields),
        footer="Synced from CompanyLedger-Server",
        url=dashboard_url,
    )


def build_submarines_embed(
    fleet: SubmarineFleetSnapshot,
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Total Capex & Upkeep", f"{fleet.capex} Gil\n{fleet.capex_note}", True),
        EmbedFieldSpec("Total Revenue", f"{fleet.revenue} Gil\n{fleet.revenue_note}", True),
        EmbedFieldSpec("Net Profit / (Cost)", f"{fleet.net_profit} Gil\n{fleet.net_note}", True),
        EmbedFieldSpec("Cost Recovery / ROI", f"{fleet.roi}\n{fleet.roi_note}", True),
    ]

    roster_lines = []
    for sub in fleet.slots:
        info = f"**{sub.slot}**: {sub.name}"
        details = []
        if sub.rank != "-":
            details.append(f"R{sub.rank}")
        if sub.build != "-":
            details.append(sub.build)
        if sub.route != "-":
            details.append(sub.route)
        if sub.status != "-":
            details.append(sub.status)
        if details:
            info += f" (`{' · '.join(details)}`)"
        roster_lines.append(info)

    if roster_lines:
        roster_lines.append(f"Fleet Est. / Cycle: **{fleet.fleet_total_est} Gil**")
        fields.append(
            EmbedFieldSpec("Fleet Roster", "\n".join(roster_lines)[:1024], False)
        )

    stock = fleet.stock
    stock_text = (
        f"MRM: **{stock.mrm_stock}** ({stock.full_repairs_left} repairs) · "
        f"Ceruleum: **{stock.ceruleum_tanks}** · FC Credits: **{stock.fc_credits}**\n"
        f"Status: {stock.restock_status}"
    )
    if stock.last_checked != "-":
        stock_text += f" · Checked {stock.last_checked} by {stock.checked_by}"
    fields.append(EmbedFieldSpec("Workshop Consumables", stock_text[:1024], False))

    return EmbedSpec(
        title=f"{fc_name} — Submersible Fleet & ROI",
        description="Workshop investment recovery, 4-sub fleet, and consumable stock.",
        color=COLOR_TEAL,
        fields=tuple(fields),
        footer="Synced from CompanyLedger-Server",
        url=dashboard_url,
    )


def build_recent_embed(
    entries: Sequence[LedgerEntry],
    count: int,
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    selected = list(reversed(entries[-count:]))
    if not selected:
        return EmbedSpec(
            title=f"{fc_name} — Recent Transactions",
            description="No transactions found in the Ledger.",
            color=COLOR_SLATE,
            url=dashboard_url,
        )

    lines = []
    for item in selected:
        who = item.member or item.category or item.scope
        note = f" — *{item.details}*" if item.details else ""
        lines.append(
            f"`{item.date}` **{item.tx_type}** ({item.chest_flow} Gil) · {who}{note}"
        )

    return EmbedSpec(
        title=f"{fc_name} — Last {len(selected)} Transactions",
        description="\n".join(lines)[:4096],
        color=COLOR_BLUE,
        footer=f"Total ledger entries: {len(entries)}",
        url=dashboard_url,
    )


def build_new_transaction_embed(
    entry: LedgerEntry,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Date", entry.date, True),
        EmbedFieldSpec("Type", entry.tx_type, True),
        EmbedFieldSpec("Chest Flow", f"{entry.chest_flow} Gil", True),
        EmbedFieldSpec("Category", entry.category or "-", True),
        EmbedFieldSpec("Member / Manager", entry.member or "-", True),
        EmbedFieldSpec("Chest Balance", f"{entry.chest_balance} Gil", True),
    ]
    if entry.details:
        fields.append(EmbedFieldSpec("Details", entry.details[:1024], False))

    return EmbedSpec(
        title=f"New FC Transaction: {entry.tx_type}",
        description=f"Scope: **{entry.scope or 'Standard'}** · Amount: **{entry.amount} Gil**",
        color=_tx_color(entry.tx_type, entry.details),
        fields=tuple(fields),
        footer=f"Submitted: {entry.submitted or entry.date}",
        url=dashboard_url,
    )


def build_audit_embed(
    result: AuditResult,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    expected_str = (
        f"{format_gil(result.expected_gil)} Gil"
        if result.expected_gil is not None
        else "Unknown"
    )
    variance_str = (
        f"{format_gil(result.variance, signed=True)} Gil"
        if result.variance is not None
        else "Unknown"
    )
    color = COLOR_GREEN if result.variance == 0 else COLOR_AMBER
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Actual In-Game Chest", f"{format_gil(result.actual_gil)} Gil", True),
        EmbedFieldSpec("Ledger Expected", expected_str, True),
        EmbedFieldSpec("Variance", variance_str, True),
        EmbedFieldSpec("Status", result.status, True),
        EmbedFieldSpec("Audited By", result.audited_by, True),
        EmbedFieldSpec("Date", result.audit_date, True),
    ]
    if result.notes:
        fields.append(EmbedFieldSpec("Notes", result.notes[:1024], False))

    return EmbedSpec(
        title="Company Chest Audit Recorded",
        description="Saved append-only audit on CompanyLedger-Server.",
        color=color,
        fields=tuple(fields),
        footer="Variance computed against CompanyLedger-Server ledger",
        url=dashboard_url,
    )


def build_log_confirmation_embed(
    tx: TransactionInput,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    kind_labels = {
        "deposit": "Member Deposit",
        "withdraw": "Member Withdrawal",
        "withdrawal": "Member Withdrawal",
        "income": "Company Income",
        "expense": "Company Expense",
    }
    label = kind_labels.get(tx.kind.lower(), tx.kind.title())
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Type", label, True),
        EmbedFieldSpec("Amount", f"{format_gil(tx.amount)} Gil", True),
        EmbedFieldSpec("Date", tx.date_str, True),
    ]
    if tx.member:
        fields.append(EmbedFieldSpec("Member", tx.member, True))
    if tx.category:
        fields.append(EmbedFieldSpec("Category", tx.category, True))
    if tx.details:
        fields.append(EmbedFieldSpec("Details", tx.details[:1024], False))

    return EmbedSpec(
        title=f"Logged {label}",
        description="Recorded transaction on CompanyLedger-Server.",
        color=_tx_color(label, tx.details),
        fields=tuple(fields),
        footer="Treasury KPIs and web UI updated immediately",
        url=dashboard_url,
    )


def build_resources_embed(
    items: Sequence[ChestResourceItem],
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    if not items:
        return EmbedSpec(
            title=f"{fc_name} — Chest Resource Watchlist",
            description="No resources tracked yet. Use `/fc resources` or add items in the Web UI Workshop tab.",
            color=COLOR_SLATE,
            url=dashboard_url,
        )

    lines = []
    for item in items[:20]:
        tab = f" ({item.chest_tab})" if item.chest_tab else ""
        if item.target_quantity > 0:
            low_flag = " ⚠️Low" if item.quantity < item.target_quantity else " ✓"
            qty_txt = f"{item.quantity}/{item.target_quantity} {item.unit}{low_flag}"
        else:
            qty_txt = f"{item.quantity} {item.unit}"
        note = f" — {item.notes}" if item.notes else ""
        lines.append(f"• **{item.name}** [{item.category}{tab}]: **{qty_txt}**{note}")

    return EmbedSpec(
        title=f"{fc_name} — Chest Resource Watchlist",
        description="\n".join(lines)[:4000],
        color=COLOR_TEAL,
        footer="Synced with CompanyLedger-Server",
        url=dashboard_url,
    )


def build_submissions_embed(
    items: Sequence[PendingSubmissionItem],
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    if not items:
        return EmbedSpec(
            title=f"{fc_name} — Pending Submissions",
            description="✓ No pending member submissions awaiting officer review.",
            color=COLOR_GREEN,
            url=dashboard_url,
        )

    lines = []
    for sub in items[:15]:
        who = sub.member_name or sub.submitted_by
        cat = f" · {sub.category}" if sub.category else ""
        note = f" — *{sub.details}*" if sub.details else ""
        lines.append(
            f"**#{sub.id}** `{sub.tx_date}` **{sub.kind.title()}** · {format_gil(sub.amount_gil)} Gil · {who}{cat}{note}"
        )

    return EmbedSpec(
        title=f"{fc_name} — Pending Submissions ({len(items)})",
        description="\n".join(lines)[:4000],
        color=COLOR_AMBER,
        footer="Use buttons below (if shown) or Web UI Treasury tab to review.",
        url=dashboard_url,
    )


def build_stock_update_embed(
    stock_resp: dict,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    st = stock_resp.get("stock") if isinstance(stock_resp.get("stock"), dict) else stock_resp
    mrm = int(st.get("total_mrm") or 0)
    repairs = int(st.get("full_repairs_left") or (mrm // 24))
    cer = int(st.get("total_ceruleum") or 0)
    credits = int(st.get("fc_credits") or 0)
    status = str(st.get("restock_status") or "Stock OK")
    color = COLOR_AMBER if "Low" in status else COLOR_GREEN
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Magitek Repair Materials", f"{mrm} ({repairs} repairs)", True),
        EmbedFieldSpec("Ceruleum Tanks", str(cer), True),
        EmbedFieldSpec("FC Credits", format_gil(credits), True),
        EmbedFieldSpec("Status", status, True),
    ]
    tx = stock_resp.get("transaction") if isinstance(stock_resp, dict) else None
    if isinstance(tx, dict) and tx.get("amount_gil"):
        fields.append(EmbedFieldSpec("Logged Expense", f"{format_gil(int(tx['amount_gil']))} Gil", True))
    return EmbedSpec(
        title="Workshop Consumables Updated",
        description="Saved on CompanyLedger-Server.",
        color=color,
        fields=tuple(fields),
        footer="Low-stock thresholds follow server FC Settings.",
        url=dashboard_url,
    )


def build_submarine_return_alert_embed(
    slots: SubmarineSlot | Sequence[SubmarineSlot],
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    items = [slots] if isinstance(slots, SubmarineSlot) else list(slots)
    if not items:
        raise ValueError("At least one submarine slot is required.")

    if len(items) == 1:
        slot = items[0]
        return EmbedSpec(
            title=f"{fc_name} — Submarine Returned!",
            description=f"**{slot.slot}: {slot.name}** has returned from route **{slot.route}** and is ready for debrief.",
            color=COLOR_TEAL,
            fields=(
                EmbedFieldSpec("Build", slot.build or "-", True),
                EmbedFieldSpec("Rank", slot.rank or "-", True),
                EmbedFieldSpec("Status", "Ready!", True),
            ),
            footer="Log return in Web UI or with /fc sub-return",
            url=dashboard_url,
        )

    fields: list[EmbedFieldSpec] = []
    for sub in items:
        val = f"Route: **{sub.route or '-'}** · Build: `{sub.build or '-'}` · Rank: **{sub.rank or '-'}**"
        if sub.return_time_unix > 0:
            val += f" · Completed: <t:{sub.return_time_unix}:t>"
        fields.append(EmbedFieldSpec(f"{sub.slot}: {sub.name}", val, False))

    return EmbedSpec(
        title=f"{fc_name} — {len(items)} Submarines Returned!",
        description=f"**{len(items)} submarines** have returned from their voyages and are ready for debrief.",
        color=COLOR_TEAL,
        fields=tuple(fields),
        footer="Batched voyages completing within 10 minutes · Log returns in Web UI or /fc sub-return",
        url=dashboard_url,
    )


def build_pending_submission_alert_embed(
    sub: PendingSubmissionItem,
    *,
    fc_name: str = "Free Company",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Submission ID", f"#{sub.id}", True),
        EmbedFieldSpec("Type", sub.kind.title(), True),
        EmbedFieldSpec("Amount", f"{format_gil(sub.amount_gil)} Gil", True),
        EmbedFieldSpec("Proposed By", sub.submitted_by, True),
        EmbedFieldSpec("Character", sub.member_name or "-", True),
        EmbedFieldSpec("Category", sub.category or "-", True),
    ]
    if sub.details:
        fields.append(EmbedFieldSpec("Details", sub.details[:1024], False))
    return EmbedSpec(
        title=f"{fc_name} — New Member Submission",
        description="A member proposed a treasury entry awaiting officer review.",
        color=COLOR_AMBER,
        fields=tuple(fields),
        footer="Approve or reject directly from the buttons below or Web UI.",
        url=dashboard_url,
    )


def build_discord_link_embed(
    profile: DiscordProfileBinding,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    char_display = profile.character_name or "(Not set — set in Web UI Account)"
    fields = (
        EmbedFieldSpec("Server Username", profile.username or "-", True),
        EmbedFieldSpec("In-Game Character", char_display, True),
        EmbedFieldSpec("Server Role", profile.role.title(), True),
    )
    return EmbedSpec(
        title="Discord Account Linked",
        description=(
            "Your Discord account is now bound to your `CompanyLedger-Server` profile. "
            "Use `/fc me` to view your balance or `/fc submit` to propose entries."
        ),
        color=COLOR_GREEN,
        fields=fields,
        footer="Unlink anytime with /fc unlink or in Web UI Account settings.",
        url=dashboard_url,
    )


def build_discord_profile_embed(
    profile: DiscordProfileBinding,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    char_name = profile.character_name or profile.username or "Member"
    bal_txt = f"{profile.total_deposit} Gil ({profile.share}, {profile.deposit_count}x)"
    if profile.total_withdrawn not in ("0", "", "-"):
        bal_txt += f"\nWithdrawn: {profile.total_withdrawn} Gil"
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("In-Game Character", profile.character_name or "(Not set)", True),
        EmbedFieldSpec("Account Role", f"{profile.role.title()} ({profile.username})", True),
        EmbedFieldSpec("Account Status", "Active ✓" if profile.is_active else "Disabled", True),
        EmbedFieldSpec("Bank Balance", bal_txt, True),
        EmbedFieldSpec("Pending Proposals", str(profile.pending_submissions), True),
    ]
    if profile.recent_transactions:
        tx_lines = [
            f"`{tx.date}` **{tx.tx_type}** ({tx.amount} Gil){' — ' + tx.details if tx.details else ''}"
            for tx in profile.recent_transactions[:5]
        ]
        fields.append(EmbedFieldSpec("Recent Activity", "\n".join(tx_lines)[:1024], False))

    return EmbedSpec(
        title=f"{char_name} — CompanyLedger Profile",
        description=f"Linked to Discord `{profile.discord_username or profile.discord_user_id}`",
        color=COLOR_GREEN if profile.is_active else COLOR_RED,
        fields=tuple(fields),
        footer="Synced live with CompanyLedger-Server",
        url=dashboard_url,
    )


def build_submission_created_embed(
    item: PendingSubmissionItem,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Submission ID", f"#{item.id}", True),
        EmbedFieldSpec("Type", item.kind.title(), True),
        EmbedFieldSpec("Amount", f"{format_gil(item.amount_gil)} Gil", True),
        EmbedFieldSpec("Character", item.member_name or item.submitted_by, True),
        EmbedFieldSpec("Status", item.status.title(), True),
    ]
    if item.category:
        fields.append(EmbedFieldSpec("Category", item.category, True))
    if item.details:
        fields.append(EmbedFieldSpec("Details", item.details[:1024], False))
    return EmbedSpec(
        title=f"Proposal Submitted (#{item.id})",
        description="Your entry has been queued for FC officer review.",
        color=COLOR_AMBER,
        fields=tuple(fields),
        footer="Officers can approve or reject in /fc pending or Web UI.",
        url=dashboard_url,
    )
