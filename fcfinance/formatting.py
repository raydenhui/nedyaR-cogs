from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from .models import (
    ActiveLoan,
    AuditResult,
    LedgerEntry,
    MemberSummary,
    OverviewSnapshot,
    SubmarineFleetSnapshot,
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


def sheet_url(spreadsheet_id: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"


def _tx_color(tx_type: str, details: str = "") -> int:
    t = tx_type.lower()
    if "deposit" in t or "income" in t:
        return COLOR_GREEN
    if "expense" in t:
        return COLOR_RED
    if "loan" in t:
        return COLOR_AMBER
    if "repay" in t:
        return COLOR_BLUE
    if "refund" in details.lower():
        return COLOR_TEAL
    return COLOR_SLATE


def build_overview_embed(
    overview: OverviewSnapshot,
    spreadsheet_id: str,
    form_url: Optional[str] = None,
    *,
    fc_name: str = "Astrovalian",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = [
        EmbedFieldSpec("Total Assets", f"{overview.total_assets} Gil", True),
        EmbedFieldSpec("Net Chest Balance", f"{overview.chest_balance} Gil", True),
        EmbedFieldSpec("Member Deposits", f"{overview.member_deposits} Gil", True),
        EmbedFieldSpec("Outstanding Loans", f"{overview.outstanding_loans} Gil", True),
        EmbedFieldSpec("Operating Income", f"{overview.operating_income} Gil", True),
        EmbedFieldSpec("Operating Expense", f"{overview.operating_expense} Gil", True),
        EmbedFieldSpec("Net Operating", f"{overview.net_operating} Gil", True),
        EmbedFieldSpec("Housing & Sub Net", f"{overview.housing_sub_net} Gil", True),
    ]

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

    if form_url:
        fields.append(
            EmbedFieldSpec("Submit Transaction", f"[Open Submission Portal]({form_url})", False)
        )

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    return EmbedSpec(
        title=f"{fc_name} — Free Company Treasury",
        description=overview.metadata,
        color=COLOR_BLUE,
        fields=tuple(fields),
        footer=overview.reconciliation_summary or "Synced from Overview",
        url=target_url,
    )


def build_members_embed(
    total: Optional[MemberSummary],
    members: Sequence[MemberSummary],
    active_loans: Sequence[ActiveLoan],
    spreadsheet_id: str,
    *,
    fc_name: str = "Astrovalian",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    fields: list[EmbedFieldSpec] = []

    if members:
        lines = []
        for m in members:
            line = (
                f"**{m.name}** — {m.total_deposit} Gil ({m.share}, {m.deposit_count}x)"
            )
            if m.arrears not in ("0", "", "-"):
                line += f" | Arrears: **{m.arrears}**"
            lines.append(line)
        fields.append(EmbedFieldSpec("Member Contributions", "\n".join(lines)[:1024], False))

    if total:
        fields.append(
            EmbedFieldSpec(
                "Summary Totals",
                (
                    f"Deposits: **{total.total_deposit} Gil** ({total.deposit_count}x) · "
                    f"Borrowed: **{total.borrowed}** · Repaid: **{total.repaid}** · "
                    f"Status: **{total.status}**"
                ),
                False,
            )
        )

    if active_loans:
        loan_lines = [
            (
                f"**{loan.member}** — Principal: {loan.principal} · Due: {loan.due_date} · "
                f"Overdue: {loan.overdue_days}d · **Owed: {loan.total_owed} Gil**"
            )
            for loan in active_loans
        ]
        fields.append(EmbedFieldSpec("Active Loans", "\n".join(loan_lines)[:1024], False))
        color = COLOR_AMBER
    else:
        fields.append(
            EmbedFieldSpec("Active Loans", "✓ No active loans — all members clear.", False)
        )
        color = COLOR_GREEN

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    return EmbedSpec(
        title=f"{fc_name} — Members & Loans",
        description="Auto-synced member capital shares and loan balances.",
        color=color,
        fields=tuple(fields),
        footer="Synced from Members",
        url=target_url,
    )


def build_submarines_embed(
    fleet: SubmarineFleetSnapshot,
    spreadsheet_id: str,
    *,
    fc_name: str = "Astrovalian",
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

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    return EmbedSpec(
        title=f"{fc_name} — Submersible Fleet & ROI",
        description="Workshop investment recovery, 4-sub fleet, and consumable stock.",
        color=COLOR_TEAL,
        fields=tuple(fields),
        footer="Synced from Submarines",
        url=target_url,
    )


def build_recent_embed(
    entries: Sequence[LedgerEntry],
    count: int,
    spreadsheet_id: str,
    *,
    fc_name: str = "Astrovalian",
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    selected = list(reversed(entries[-count:]))
    if not selected:
        return EmbedSpec(
            title=f"{fc_name} — Recent Transactions",
            description="No transactions found in the Ledger.",
            color=COLOR_SLATE,
            url=target_url,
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
        url=target_url,
    )


def build_new_transaction_embed(
    entry: LedgerEntry,
    spreadsheet_id: str,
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

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    return EmbedSpec(
        title=f"New FC Transaction: {entry.tx_type}",
        description=f"Scope: **{entry.scope or 'Standard'}** · Amount: **{entry.amount} Gil**",
        color=_tx_color(entry.tx_type, entry.details),
        fields=tuple(fields),
        footer=f"Submitted: {entry.submitted or entry.date}",
        url=target_url,
    )


def build_audit_embed(
    result: AuditResult,
    spreadsheet_id: str,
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

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    desc = (
        "Saved append-only audit on CompanyLedger-Server."
        if dashboard_url
        else "Updated manual audit cells (`Overview!B58:D58, H58`)."
    )
    footer = (
        "Variance computed against CompanyLedger-Server ledger"
        if dashboard_url
        else "Formula variance evaluated automatically by Google Sheets"
    )
    return EmbedSpec(
        title="Company Chest Audit Recorded",
        description=desc,
        color=color,
        fields=tuple(fields),
        footer=footer,
        url=target_url,
    )


def build_log_confirmation_embed(
    tx: TransactionInput,
    spreadsheet_id: str,
    *,
    dashboard_url: Optional[str] = None,
) -> EmbedSpec:
    kind_labels = {
        "deposit": "Member Deposit",
        "income": "Company Income",
        "expense": "Company Expense",
        "loan": "Member Loan",
        "repay": "Loan Repayment",
        "repayment": "Loan Repayment",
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
    if tx.kind.lower() == "loan":
        fields.append(EmbedFieldSpec("No-Interest Period", f"{tx.no_interest_days} days", True))
    if tx.details:
        fields.append(EmbedFieldSpec("Details", tx.details[:1024], False))

    target_url = dashboard_url or (sheet_url(spreadsheet_id) if spreadsheet_id else None)
    desc = (
        "Recorded transaction on CompanyLedger-Server."
        if dashboard_url
        else "Appended directly to `FormRecord(Current)`."
    )
    footer = (
        "Treasury KPIs and web UI updated immediately"
        if dashboard_url
        else "Ledger, Overview, and Members tabs recalculate automatically"
    )
    return EmbedSpec(
        title=f"Logged {label}",
        description=desc,
        color=_tx_color(label, tx.details),
        fields=tuple(fields),
        footer=footer,
        url=target_url,
    )
