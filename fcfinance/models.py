from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Sequence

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
    "event": "Events",
    "events": "Events",
    "buff": "FC Actions / Buffs",
    "buffs": "FC Actions / Buffs",
    "fcaction": "FC Actions / Buffs",
    "fcactions": "FC Actions / Buffs",
    "donation": "Donations",
    "donations": "Donations",
    "sale": "Sales",
    "sales": "Sales",
    "other": "Others",
    "others": "Others",
}


@dataclass(frozen=True)
class BudgetFundSummary:
    name: str
    target_gil: int = 0
    current_gil: int = 0
    progress_percent: float = 0.0
    mode: str = "net_balance"


@dataclass(frozen=True)
class ServerCategory:
    id: int
    kind: str
    name: str
    is_workshop_metric: bool = False


@dataclass(frozen=True)
class OverviewSnapshot:
    metadata: str
    total_assets: str
    chest_balance: str
    member_deposits: str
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
    savings_goal_name: str = ""
    savings_goal_gil: int = 0
    chest_balance_raw: int = 0
    pending_submissions: int = 0
    preset: str = ""
    privacy_mode: str = "open"
    redacted: bool = False
    member_banking_enabled: bool = True
    member_shares_enabled: bool = True
    budget_funds: tuple[BudgetFundSummary, ...] = ()


@dataclass(frozen=True)
class MemberSummary:
    name: str
    total_deposit: str
    share: str
    deposit_count: str
    last_deposit: str
    withdrawn: str = "0"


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
    return_time_unix: int = 0


@dataclass(frozen=True)
class ChestResourceItem:
    id: int
    name: str
    category: str
    quantity: int
    target_quantity: int
    unit: str
    chest_tab: str
    notes: str
    updated_at: str


@dataclass(frozen=True)
class PendingSubmissionItem:
    id: int
    submitted_by: str
    tx_date: str
    kind: str
    category: str
    member_name: str
    amount_gil: int
    details: str
    status: str
    review_note: str = ""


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
    kind: str  # "deposit" | "withdrawal" | "income" | "expense"
    amount: int
    date_str: str
    member: str = ""
    category: str = ""
    details: str = ""


@dataclass(frozen=True)
class DiscordProfileBinding:
    bound: bool
    subject: str
    user_id: int
    username: str
    character_name: str
    role: str
    is_active: bool
    discord_user_id: str
    discord_username: str
    total_deposit: str = "0"
    share: str = "0.0%"
    deposit_count: str = "0"
    total_withdrawn: str = "0"
    pending_submissions: int = 0
    recent_transactions: tuple[LedgerEntry, ...] = ()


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


def normalize_category(
    raw: str,
    tx_kind: str,
    *,
    valid_categories: Optional[Sequence[str]] = None,
    allow_custom: bool = False,
) -> str:
    """Resolve category aliases to canonical transaction categories."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Category cannot be empty.")

    defaults = INCOME_CATEGORIES if tx_kind == "income" else EXPENSE_CATEGORIES
    valid = tuple(valid_categories) if valid_categories else defaults
    for option in valid:
        if cleaned.lower() == option.lower():
            return option

    key = re.sub(r"[^a-z]", "", cleaned.lower())
    mapped = CATEGORY_ALIASES.get(key)
    if mapped:
        for option in valid:
            if option.lower() == mapped.lower():
                return option
        if valid_categories is not None and mapped in defaults:
            return mapped
        if valid_categories is None and mapped in defaults:
            return mapped

    if allow_custom:
        return mapped if mapped else cleaned[:80]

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


def parse_submit_tail(kind: str, tail: str) -> tuple[str, str]:
    """Parse prefix `[p]fcf submit` tail into `(category, details)`."""
    k = kind.strip().lower()
    cleaned = tail.strip()
    if k in ("income", "expense"):
        if not cleaned:
            return "Others", ""
        valid = INCOME_CATEGORIES if k == "income" else EXPENSE_CATEGORIES
        low = cleaned.lower()
        for cat in valid:
            if low.startswith(cat.lower()) and (len(cleaned) == len(cat) or cleaned[len(cat)].isspace()):
                return cat, cleaned[len(cat) :].strip()
        parts = cleaned.split(maxsplit=1)
        try:
            canonical = normalize_category(parts[0], k)
            rest = parts[1].strip() if len(parts) > 1 else ""
            return canonical, rest
        except ValueError:
            return "Others", cleaned
    return "", cleaned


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


def format_return_countdown(return_unix: int, now_ts: Optional[float] = None) -> str:
    """Format a submarine return Unix timestamp as Idle, Ready!, or Xd YYh / Xh YYm / Xm."""
    if not return_unix or return_unix <= 0:
        return "Idle"
    now = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts
    remaining = int(return_unix - now)
    if remaining <= 0:
        return "Ready!"
    total_mins = max(1, (remaining + 59) // 60)
    total_hours, mins = divmod(total_mins, 60)
    days, hours = divmod(total_hours, 24)
    if days >= 1:
        return f"{days}d {hours:02d}h"
    if total_hours >= 1:
        return f"{total_hours}h {mins:02d}m"
    return f"{total_mins}m"


_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([dhm])")


def parse_duration_minutes(raw: str) -> int:
    """Parse voyage duration like '18h', '24h30m', '1d12h', '90m', '24' (hours), or 'idle'/'0'."""
    text = (raw or "").strip().lower()
    if not text:
        raise ValueError("Duration cannot be empty.")
    if text in ("0", "0h", "0m", "idle", "none"):
        return 0

    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        hours = float(text)
        mins = int(round(hours * 60))
    else:
        compact = re.sub(r"\s+", "", text)
        pos = 0
        total = 0.0
        for match in _DURATION_TOKEN_RE.finditer(compact):
            if match.start() != pos:
                raise ValueError(f"Invalid duration {raw!r}. Use forms like 18h, 24h30m, 1d12h, or 90m.")
            val = float(match.group(1))
            unit = match.group(2)
            mult = 1440.0 if unit == "d" else 60.0 if unit == "h" else 1.0
            total += val * mult
            pos = match.end()
        if pos != len(compact) or pos == 0:
            raise ValueError(f"Invalid duration {raw!r}. Use forms like 18h, 24h30m, 1d12h, or 90m.")
        mins = int(round(total))

    if mins < 0 or mins > 30 * 24 * 60:
        raise ValueError("Duration must be between 0 minutes and 30 days.")
    return mins
