from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional, Sequence
from urllib.parse import urlparse

FORM_RECORD_SHEET = "FormRecord(Current)"
OVERVIEW_SHEET = "Overview"
MEMBERS_SHEET = "Members"
SUBMARINES_SHEET = "Submarines"
LEDGER_SHEET = "Ledger"

INCOME_CATEGORIES = (
    "Submarine / Workshop",
    "Market Board / Crafting",
    "Others",
)

EXPENSE_CATEGORIES = (
    "Submarine / Workshop",
    "Housing",
    "Consumables Buying",
    "Member Continuing Fund",
    "Others",
)

CATEGORY_ALIASES = {
    "sub": "Submarine / Workshop",
    "subs": "Submarine / Workshop",
    "submarine": "Submarine / Workshop",
    "submarines": "Submarine / Workshop",
    "workshop": "Submarine / Workshop",
    "mb": "Market Board / Crafting",
    "market": "Market Board / Crafting",
    "marketboard": "Market Board / Crafting",
    "craft": "Market Board / Crafting",
    "crafting": "Market Board / Crafting",
    "house": "Housing",
    "housing": "Housing",
    "furniture": "Housing",
    "consumable": "Consumables Buying",
    "consumables": "Consumables Buying",
    "mrm": "Consumables Buying",
    "ceruleum": "Consumables Buying",
    "repair": "Consumables Buying",
    "fund": "Member Continuing Fund",
    "memberfund": "Member Continuing Fund",
    "continuing": "Member Continuing Fund",
    "other": "Others",
    "others": "Others",
}


@dataclass(frozen=True)
class OverviewSnapshot:
    metadata: str
    total_assets: str
    chest_balance: str
    member_deposits: str
    outstanding_loans: str
    operating_income: str
    operating_expense: str
    net_operating: str
    housing_sub_net: str
    reconciliation_summary: str
    audit_date: str = ""
    audited_by: str = ""
    actual_chest: str = ""
    ledger_expected: str = ""
    audit_variance: str = ""
    audit_status: str = ""
    audit_notes: str = ""


@dataclass(frozen=True)
class MemberSummary:
    name: str
    total_deposit: str
    share: str
    deposit_count: str
    last_deposit: str
    borrowed: str
    repaid: str
    arrears: str
    status: str


@dataclass(frozen=True)
class ActiveLoan:
    member: str
    principal: str
    due_date: str
    overdue_days: str
    total_owed: str


@dataclass(frozen=True)
class SubmarineSlot:
    slot: str
    name: str
    rank: str
    build: str
    route: str
    status: str
    est_gil_per_cycle: str
    notes: str


@dataclass(frozen=True)
class ConsumablesStock:
    mrm_stock: str
    full_repairs_left: str
    ceruleum_tanks: str
    fc_credits: str
    last_checked: str
    checked_by: str
    restock_status: str


@dataclass(frozen=True)
class SubmarineFleetSnapshot:
    capex: str
    revenue: str
    net_profit: str
    roi: str
    capex_note: str
    revenue_note: str
    net_note: str
    roi_note: str
    slots: tuple[SubmarineSlot, ...]
    fleet_total_est: str
    stock: ConsumablesStock


@dataclass(frozen=True)
class LedgerEntry:
    date: str
    tx_type: str
    category: str
    scope: str
    member: str
    amount: str
    chest_flow: str
    asset_impact: str
    chest_balance: str
    details: str
    submitted: str


@dataclass(frozen=True)
class AuditResult:
    audit_date: str
    audited_by: str
    actual_gil: int
    expected_gil: Optional[int]
    variance: Optional[int]
    status: str
    notes: str


@dataclass(frozen=True)
class TransactionInput:
    kind: str  # "deposit" | "income" | "expense" | "loan" | "repay"
    amount: int
    date_str: str
    member: str = ""
    category: str = ""
    no_interest_days: int = 0
    details: str = ""


def _cell(row: Sequence[str], idx: int, default: str = "") -> str:
    if idx < 0 or idx >= len(row):
        return default
    val = str(row[idx]).strip()
    return val if val else default


def _row(rows: Sequence[Sequence[str]], idx: int) -> Sequence[str]:
    if idx < 0 or idx >= len(rows):
        return ()
    return rows[idx]


def extract_spreadsheet_id(value: str) -> str:
    """Extract a Google Spreadsheet ID from either a raw ID or full URL."""
    raw = value.strip()
    if not raw:
        raise ValueError("Spreadsheet ID or URL cannot be empty.")

    if "://" in raw:
        parsed = urlparse(raw)
        match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", parsed.path)
        if not match:
            raise ValueError("Could not find a spreadsheet ID in that URL.")
        return match.group(1)

    if not re.fullmatch(r"[a-zA-Z0-9-_]{15,}", raw):
        raise ValueError(
            "Invalid spreadsheet ID. Pass the ID from the sheet URL or the full URL."
        )
    return raw


def parse_gil(value: str | int | float) -> int:
    """Parse human-friendly Gil amounts such as '1,500,000', '1.5m', '450k', or '+250000'."""
    if isinstance(value, bool):
        raise ValueError("Amount cannot be a boolean.")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            return int(round(value))
        return int(value)

    text = str(value).strip().lower()
    if not text:
        raise ValueError("Amount cannot be empty.")

    # Remove commas, underscores, spaces, currency suffix
    text = text.replace(",", "").replace("_", "").replace(" ", "")
    if text.endswith("gil"):
        text = text[:-3].strip()

    multiplier = 1
    if text.endswith("b"):
        multiplier = 1_000_000_000
        text = text[:-1]
    elif text.endswith("m"):
        multiplier = 1_000_000
        text = text[:-1]
    elif text.endswith("k"):
        multiplier = 1_000
        text = text[:-1]

    if not text or not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
        raise ValueError(f"Invalid Gil amount: {value!r}")

    if "." in text and multiplier == 1:
        raise ValueError(f"Fractional Gil is only valid with k/m/b suffix: {value!r}")

    amount = int(round(float(text) * multiplier))
    return amount


def format_gil(amount: int, signed: bool = False) -> str:
    """Format an integer Gil amount with thousands separators."""
    if signed:
        return f"{amount:+,d}"
    return f"{amount:,d}"


def normalize_category(raw: str, tx_kind: str) -> str:
    """Resolve category aliases to canonical Form choices."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Category cannot be empty.")

    valid = INCOME_CATEGORIES if tx_kind == "income" else EXPENSE_CATEGORIES
    for option in valid:
        if cleaned.lower() == option.lower():
            return option

    key = re.sub(r"[^a-z]", "", cleaned.lower())
    mapped = CATEGORY_ALIASES.get(key)
    if mapped and mapped in valid:
        return mapped

    choices = ", ".join(valid)
    raise ValueError(f"Unknown category {raw!r}. Valid options: {choices}")


def normalize_date_iso(value: Optional[str] = None, now: Optional[datetime] = None) -> str:
    """Return YYYY-MM-DD validated date string (defaults to today UTC)."""
    if value is None or not value.strip():
        dt = now or datetime.now(timezone.utc)
        return dt.strftime("%Y-%m-%d")
    raw = value.strip()
    try:
        dt = datetime.strptime(raw, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Date must use YYYY-MM-DD format, got {value!r}.") from exc
    return dt.strftime("%Y-%m-%d")


def parse_loan_tail(tail: str, default_days: int = 0) -> tuple[int, str]:
    """Parse optional integer no-interest days followed by details text for loan logs."""
    cleaned = tail.strip()
    if not cleaned:
        return default_days, ""
    parts = cleaned.split(maxsplit=1)
    if parts[0].isdigit():
        days = int(parts[0])
        rest = parts[1].strip() if len(parts) > 1 else ""
        return days, rest
    return default_days, cleaned


def build_form_record_row(
    tx: TransactionInput,
    timestamp_str: Optional[str] = None,
    now: Optional[datetime] = None,
) -> list[str | int]:
    """Build a 27-column row (A:AA) matching FormRecord(Current)."""
    if tx.amount <= 0:
        raise ValueError("Transaction amount must be greater than zero.")

    ts = timestamp_str or (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
    date_iso = normalize_date_iso(tx.date_str, now=now)
    row: list[str | int] = [""] * 27
    row[0] = ts

    kind = tx.kind.lower()
    if kind == "deposit":
        if not tx.member.strip():
            raise ValueError("Member name is required for Deposit.")
        row[1] = "Deposit"
        row[2] = tx.member.strip()
        row[3] = date_iso
        row[4] = tx.amount
        row[5] = tx.details.strip()
    elif kind == "loan":
        if not tx.member.strip():
            raise ValueError("Member name is required for Loan.")
        if tx.no_interest_days < 0:
            raise ValueError("No-interest days cannot be negative.")
        row[1] = "Loan or pay off"
        row[6] = tx.member.strip()
        row[7] = "Loan"
        row[8] = date_iso
        row[9] = tx.no_interest_days
        row[10] = tx.amount
        row[11] = tx.details.strip()
    elif kind in ("repay", "repayment"):
        if not tx.member.strip():
            raise ValueError("Member name is required for Repayment.")
        row[1] = "Loan or pay off"
        row[6] = tx.member.strip()
        row[7] = "Repayment"
        row[12] = date_iso
        row[13] = tx.amount
        row[14] = tx.details.strip()
    elif kind == "income":
        category = normalize_category(tx.category, "income")
        row[1] = "Company income"
        row[19] = category
        row[20] = date_iso
        row[21] = tx.amount
        row[22] = tx.details.strip()
    elif kind == "expense":
        category = normalize_category(tx.category, "expense")
        row[1] = "Company Expenses"
        row[23] = category
        row[24] = date_iso
        row[25] = tx.amount
        row[26] = tx.details.strip()
    else:
        raise ValueError(f"Unsupported transaction kind: {tx.kind!r}")

    return row


def parse_overview(
    header_and_kpis: Sequence[Sequence[str]],
    audit_row: Sequence[Sequence[str]] = (),
    recon_rows: Sequence[Sequence[str]] = (),
) -> OverviewSnapshot:
    """Parse Overview!B3:I11, Overview!B58:H58, and Overview!F39:I41."""
    # Range B3:I11 -> index 0 is row 3 (col B=0)
    # index 3 is row 6 (B=0, D=2, F=4, H=6)
    # index 7 is row 10 (B=0, D=2, F=4, H=6)
    metadata = _cell(_row(header_and_kpis, 0), 0, "Astrovalian Free Company")
    kpi1 = _row(header_and_kpis, 3)
    kpi2 = _row(header_and_kpis, 7)

    audit = _row(audit_row, 0)
    recon_parts = []
    for r in recon_rows:
        left_label = _cell(r, 0)
        left_val = _cell(r, 1)
        if left_label and left_val:
            recon_parts.append(f"{left_label}: {left_val}")

    return OverviewSnapshot(
        metadata=metadata,
        total_assets=_cell(kpi1, 0, "0"),
        chest_balance=_cell(kpi1, 2, "0"),
        member_deposits=_cell(kpi1, 4, "0"),
        outstanding_loans=_cell(kpi1, 6, "0"),
        operating_income=_cell(kpi2, 0, "0"),
        operating_expense=_cell(kpi2, 2, "0"),
        net_operating=_cell(kpi2, 4, "0"),
        housing_sub_net=_cell(kpi2, 6, "0"),
        reconciliation_summary=" | ".join(recon_parts),
        audit_date=_cell(audit, 0),
        audited_by=_cell(audit, 1),
        actual_chest=_cell(audit, 2),
        ledger_expected=_cell(audit, 3),
        audit_variance=_cell(audit, 4),
        audit_status=_cell(audit, 5),
        audit_notes=_cell(audit, 6),
    )


def parse_members(
    summary_rows: Sequence[Sequence[str]],
    loan_rows: Sequence[Sequence[str]],
) -> tuple[Optional[MemberSummary], list[MemberSummary], list[ActiveLoan]]:
    """Parse Members!A6:I18 and Members!E22:I26."""
    total: Optional[MemberSummary] = None
    members: list[MemberSummary] = []

    for row in summary_rows:
        name = _cell(row, 0)
        if not name:
            continue
        item = MemberSummary(
            name=name,
            total_deposit=_cell(row, 1, "0"),
            share=_cell(row, 2, "0.0%"),
            deposit_count=_cell(row, 3, "0"),
            last_deposit=_cell(row, 4, "-"),
            borrowed=_cell(row, 5, "0"),
            repaid=_cell(row, 6, "0"),
            arrears=_cell(row, 7, "0"),
            status=_cell(row, 8, "-"),
        )
        if name.upper().startswith("TOTAL"):
            total = item
        else:
            members.append(item)

    active_loans: list[ActiveLoan] = []
    for row in loan_rows:
        member = _cell(row, 0)
        if not member or member.startswith("✓") or "No active loans" in member:
            continue
        active_loans.append(
            ActiveLoan(
                member=member,
                principal=_cell(row, 1, "0"),
                due_date=_cell(row, 2, "-"),
                overdue_days=_cell(row, 3, "0"),
                total_owed=_cell(row, 4, "0"),
            )
        )

    return total, members, active_loans


def parse_submarines(
    kpi_rows: Sequence[Sequence[str]],
    roster_rows: Sequence[Sequence[str]],
    stock_rows: Sequence[Sequence[str]],
) -> SubmarineFleetSnapshot:
    """Parse Submarines!A6:H7, Submarines!A11:H15, and Submarines!A19:G19."""
    # kpi_rows: row 6 (index 0), row 7 (index 1); A=0, C=2, E=4, G=6
    r6 = _row(kpi_rows, 0)
    r7 = _row(kpi_rows, 1)

    slots: list[SubmarineSlot] = []
    fleet_total_est = "0"
    for row in roster_rows:
        slot_label = _cell(row, 0)
        if not slot_label:
            continue
        if slot_label.upper().startswith("FLEET TOTAL"):
            fleet_total_est = _cell(row, 6, "0")
            continue
        slots.append(
            SubmarineSlot(
                slot=slot_label,
                name=_cell(row, 1, "(unnamed)"),
                rank=_cell(row, 2, "-"),
                build=_cell(row, 3, "-"),
                route=_cell(row, 4, "-"),
                status=_cell(row, 5, "-"),
                est_gil_per_cycle=_cell(row, 6, "0"),
                notes=_cell(row, 7),
            )
        )

    srow = _row(stock_rows, 0)
    stock = ConsumablesStock(
        mrm_stock=_cell(srow, 0, "-"),
        full_repairs_left=_cell(srow, 1, "-"),
        ceruleum_tanks=_cell(srow, 2, "-"),
        fc_credits=_cell(srow, 3, "-"),
        last_checked=_cell(srow, 4, "-"),
        checked_by=_cell(srow, 5, "-"),
        restock_status=_cell(srow, 6, "-"),
    )

    return SubmarineFleetSnapshot(
        capex=_cell(r6, 0, "0"),
        revenue=_cell(r6, 2, "0"),
        net_profit=_cell(r6, 4, "0"),
        roi=_cell(r6, 6, "0.0%"),
        capex_note=_cell(r7, 0),
        revenue_note=_cell(r7, 2),
        net_note=_cell(r7, 4),
        roi_note=_cell(r7, 6),
        slots=tuple(slots),
        fleet_total_est=fleet_total_est,
        stock=stock,
    )


def parse_ledger(rows: Sequence[Sequence[str]]) -> list[LedgerEntry]:
    """Parse Ledger!A4:K rows."""
    entries: list[LedgerEntry] = []
    for row in rows:
        date = _cell(row, 0)
        tx_type = _cell(row, 1)
        if not date or not tx_type:
            continue
        entries.append(
            LedgerEntry(
                date=date,
                tx_type=tx_type,
                category=_cell(row, 2),
                scope=_cell(row, 3),
                member=_cell(row, 4),
                amount=_cell(row, 5, "0"),
                chest_flow=_cell(row, 6, "0"),
                asset_impact=_cell(row, 7, "0"),
                chest_balance=_cell(row, 8, "0"),
                details=_cell(row, 9),
                submitted=_cell(row, 10),
            )
        )
    return entries


def ledger_entry_key(entry: LedgerEntry) -> str:
    """Create a stable deduplication fingerprint for a ledger entry."""
    parts = (
        entry.submitted,
        entry.date,
        entry.tx_type,
        entry.category,
        entry.member,
        entry.amount,
        entry.details,
    )
    return "|".join(p.strip() for p in parts)
