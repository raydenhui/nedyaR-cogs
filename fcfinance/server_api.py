from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Optional
from urllib.parse import urlparse

import aiohttp

from .models import (
    ActiveLoan,
    AuditResult,
    ConsumablesStock,
    LedgerEntry,
    MemberSummary,
    OverviewSnapshot,
    SubmarineFleetSnapshot,
    SubmarineSlot,
    TransactionInput,
    format_gil,
    normalize_date_iso,
)

log = logging.getLogger("red.nedyar.fcfinance")


class ServerNotConfiguredError(Exception):
    """Raised when CompanyLedger-Server URL or API key is missing."""


class ServerApiError(Exception):
    """Raised when CompanyLedger-Server returns an HTTP or payload error."""


def validate_server_url(raw_url: str) -> str:
    """Validate and normalize a CompanyLedger-Server base URL."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("Server URL cannot be empty.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Server URL must start with http:// or https://.")
    return cleaned


def _format_return_unix(return_unix: int, now_ts: Optional[float] = None) -> str:
    if not return_unix or return_unix <= 0:
        return "Idle"
    now = time.time() if now_ts is None else now_ts
    remaining = int(return_unix - now)
    if remaining <= 0:
        return "Ready!"
    days = remaining // 86400
    hours = (remaining % 86400) // 3600
    mins = max(1, (remaining % 3600 + 59) // 60)
    if days >= 1:
        return f"{days}d {hours:02d}h"
    if hours >= 1:
        return f"{hours}h {mins:02d}m"
    return f"{mins}m"


class CompanyLedgerServerClient:
    """Async REST API client for CompanyLedger-Server (/api/v1)."""

    def __init__(
        self,
        server_url: Optional[str],
        api_key: Optional[str],
        timeout_seconds: int = 20,
    ):
        self._base_url = server_url.strip().rstrip("/") if server_url else ""
        self._api_key = api_key.strip() if api_key else ""
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url and self._api_key)

    async def _get_session(self) -> aiohttp.ClientSession:
        async with self._session_lock:
            if self._session is None or self._session.closed:
                self._session = aiohttp.ClientSession()
            return self._session

    async def close(self) -> None:
        async with self._session_lock:
            if self._session and not self._session.closed:
                await self._session.close()
            self._session = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if not self._base_url:
            raise ServerNotConfiguredError("CompanyLedger-Server URL is not configured.")
        if require_auth and not self._api_key:
            raise ServerNotConfiguredError("CompanyLedger-Server API key is not configured.")

        session = await self._get_session()
        url = f"{self._base_url}{path}"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        async with session.request(
            method, url, headers=headers, timeout=self._timeout, **kwargs
        ) as resp:
            if resp.status >= 400:
                detail = ""
                with contextlib.suppress(Exception):
                    payload = await resp.json(content_type=None)
                    if isinstance(payload, dict):
                        detail = str(payload.get("error") or payload.get("message") or "")
                raise ServerApiError(
                    f"HTTP {resp.status}{': ' + detail if detail else ''}"
                )
            data = await resp.json(content_type=None)
            return data if isinstance(data, dict) else {}

    async def check_health(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/health", require_auth=False)

    async def fetch_overview(self) -> tuple[OverviewSnapshot, str]:
        data = await self._request("GET", "/api/v1/overview")
        fc_name = str(data.get("fc_name") or "Free Company")
        total_records = int(data.get("total_records") or 0)
        last_tx = str(data.get("last_transaction_date") or "-")
        metadata = f"Last Transaction: {last_tx} · Total Records: {total_records} · Currency: Gil"

        audit = data.get("latest_audit") if isinstance(data.get("latest_audit"), dict) else None
        audit_date = str(audit.get("audit_date") or "") if audit else ""
        audited_by = str(audit.get("audited_by") or "") if audit else ""
        actual_chest = format_gil(int(audit.get("actual_gil") or 0)) if audit else ""
        ledger_expected = format_gil(int(audit.get("expected_gil") or 0)) if audit else ""
        audit_variance = (
            format_gil(int(audit.get("variance_gil") or 0), signed=True) if audit else ""
        )
        audit_status = str(audit.get("status") or "") if audit else ""
        audit_notes = str(audit.get("notes") or "") if audit else ""

        recon_ok = bool(data.get("reconciliation_ok", True))
        snap = OverviewSnapshot(
            metadata=metadata,
            total_assets=format_gil(int(data.get("total_assets_gil") or 0)),
            chest_balance=format_gil(int(data.get("chest_balance_gil") or 0)),
            member_deposits=format_gil(int(data.get("member_deposits_gil") or 0)),
            outstanding_loans=format_gil(int(data.get("outstanding_loans_gil") or 0)),
            operating_income=format_gil(int(data.get("operating_income_gil") or 0)),
            operating_expense=format_gil(int(data.get("operating_expense_gil") or 0)),
            net_operating=format_gil(int(data.get("net_operating_gil") or 0), signed=True),
            housing_sub_net=format_gil(int(data.get("housing_sub_net_gil") or 0)),
            reconciliation_summary=(
                "Reconciled ✓ (CompanyLedger-Server)"
                if recon_ok
                else "Reconciliation mismatch (CompanyLedger-Server)"
            ),
            audit_date=audit_date,
            audited_by=audited_by,
            actual_chest=actual_chest,
            ledger_expected=ledger_expected,
            audit_variance=audit_variance,
            audit_status=audit_status,
            audit_notes=audit_notes,
        )
        return snap, fc_name

    async def fetch_members(
        self,
    ) -> tuple[Optional[MemberSummary], list[MemberSummary], list[ActiveLoan]]:
        data = await self._request("GET", "/api/v1/members")

        def _to_member(item: dict[str, Any]) -> MemberSummary:
            return MemberSummary(
                name=str(item.get("name") or "-"),
                total_deposit=format_gil(int(item.get("total_deposit_gil") or 0)),
                share=f"{float(item.get('share_percent') or 0.0):.1f}%",
                deposit_count=str(int(item.get("deposit_count") or 0)),
                last_deposit=str(item.get("last_deposit") or "-"),
                borrowed=format_gil(int(item.get("borrowed_gil") or 0)),
                repaid=format_gil(int(item.get("repaid_gil") or 0)),
                arrears=format_gil(int(item.get("arrears_gil") or 0)),
                status=str(item.get("status") or "-"),
            )

        total_raw = data.get("total")
        total = _to_member(total_raw) if isinstance(total_raw, dict) else None

        members = [
            _to_member(item)
            for item in (data.get("members") or [])
            if isinstance(item, dict)
        ]

        active_loans = [
            ActiveLoan(
                member=str(loan.get("member") or "-"),
                principal=format_gil(int(loan.get("principal_gil") or 0)),
                due_date=str(loan.get("due_date") or "-"),
                overdue_days=str(int(loan.get("overdue_days") or 0)),
                total_owed=format_gil(int(loan.get("total_owed_gil") or 0)),
            )
            for loan in (data.get("active_loans") or [])
            if isinstance(loan, dict)
        ]
        return total, members, active_loans

    async def fetch_submarines(self) -> SubmarineFleetSnapshot:
        data = await self._request("GET", "/api/v1/submarines")
        roi = data.get("roi") if isinstance(data.get("roi"), dict) else {}
        capex = int(roi.get("capex_gil") or 0)
        rev = int(roi.get("revenue_gil") or 0)
        net = int(roi.get("net_profit_gil") or 0)
        roi_pct = float(roi.get("roi_percent") or 0.0)
        exp_n = int(roi.get("expense_entries") or 0)
        inc_n = int(roi.get("income_entries") or 0)

        slots: list[SubmarineSlot] = []
        fleet_est = 0
        now_ts = time.time()
        for sub in data.get("fleet") or []:
            if not isinstance(sub, dict):
                continue
            slot_num = int(sub.get("slot_index") or 0)
            est = int(sub.get("est_gil_per_cycle") or 0)
            fleet_est += est
            slots.append(
                SubmarineSlot(
                    slot=f"Sub {slot_num}",
                    name=str(sub.get("name") or f"Sub {slot_num}"),
                    rank=str(int(sub.get("rank") or 0)),
                    build=str(sub.get("build_code") or "-"),
                    route=str(sub.get("route_code") or "-"),
                    status=_format_return_unix(int(sub.get("return_time_unix") or 0), now_ts),
                    est_gil_per_cycle=format_gil(est),
                    notes=str(sub.get("notes") or ""),
                )
            )

        st = data.get("stock") if isinstance(data.get("stock"), dict) else None
        if st:
            total_mrm = int(st.get("total_mrm") or 0)
            repairs_left = int(st.get("full_repairs_left") or (total_mrm // 24))
            total_ceruleum = int(st.get("total_ceruleum") or 0)
            stock = ConsumablesStock(
                mrm_stock=str(total_mrm),
                full_repairs_left=str(repairs_left),
                ceruleum_tanks=str(total_ceruleum),
                fc_credits=str(int(st.get("fc_credits") or 0)),
                last_checked=str(st.get("captured_at") or "-")[:10],
                checked_by=str(st.get("captured_by") or "-"),
                restock_status=str(st.get("restock_status") or "Stock OK"),
            )
        else:
            stock = ConsumablesStock("-", "-", "-", "-", "-", "-", "Awaiting plugin sync")

        return SubmarineFleetSnapshot(
            capex=format_gil(capex),
            revenue=format_gil(rev),
            net_profit=format_gil(net, signed=True),
            roi=f"{roi_pct:.1f}%",
            capex_note=f"{exp_n} expense entry(s)",
            revenue_note=f"{inc_n} income entry(s)",
            net_note="Break-even reached" if net >= 0 else f"{format_gil(abs(net))} Gil to break even",
            roi_note=f"Net ROI: {roi_pct:.1f}%",
            slots=tuple(slots),
            fleet_total_est=format_gil(fleet_est),
            stock=stock,
        )

    async def fetch_ledger(self, limit: int = 500) -> list[LedgerEntry]:
        data = await self._request(
            "GET", f"/api/v1/transactions?limit={limit}&order=asc"
        )
        entries: list[LedgerEntry] = []
        for item in data.get("items") or []:
            if not isinstance(item, dict):
                continue
            entries.append(
                LedgerEntry(
                    date=str(item.get("tx_date") or ""),
                    tx_type=str(item.get("kind") or "").title(),
                    category=str(item.get("category") or ""),
                    scope=str(item.get("scope") or "").replace("_", " ").title(),
                    member=str(item.get("member_name") or ""),
                    amount=format_gil(int(item.get("amount_gil") or 0)),
                    chest_flow=format_gil(int(item.get("chest_flow_gil") or 0), signed=True),
                    asset_impact=format_gil(int(item.get("asset_impact_gil") or 0), signed=True),
                    chest_balance=format_gil(int(item.get("chest_balance_gil") or 0)),
                    details=str(item.get("details") or ""),
                    submitted=str(item.get("created_at") or ""),
                )
            )
        return entries

    async def record_chest_audit(
        self,
        actual_gil: int,
        audited_by: str,
        notes: str = "",
        audit_date: Optional[str] = None,
    ) -> AuditResult:
        date_iso = normalize_date_iso(audit_date)
        data = await self._request(
            "POST",
            "/api/v1/audits",
            json={
                "actual_gil": actual_gil,
                "audited_by": audited_by.strip(),
                "audit_date": date_iso,
                "notes": notes.strip(),
                "source": "discord",
            },
        )
        return AuditResult(
            audit_date=str(data.get("audit_date") or date_iso),
            audited_by=str(data.get("audited_by") or audited_by.strip()),
            actual_gil=int(data.get("actual_gil") if data.get("actual_gil") is not None else actual_gil),
            expected_gil=int(data["expected_gil"]) if data.get("expected_gil") is not None else None,
            variance=int(data["variance_gil"]) if data.get("variance_gil") is not None else None,
            status=str(data.get("status") or "Matched"),
            notes=str(data.get("notes") or notes.strip()),
        )

    async def append_transaction(self, tx: TransactionInput) -> dict[str, Any]:
        kind = tx.kind.lower()
        if kind == "repay":
            kind = "repayment"
        return await self._request(
            "POST",
            "/api/v1/transactions",
            json={
                "kind": kind,
                "category": tx.category,
                "member_name": tx.member.strip(),
                "amount_gil": tx.amount,
                "tx_date": normalize_date_iso(tx.date_str),
                "no_interest_days": max(0, tx.no_interest_days),
                "details": tx.details.strip(),
                "source": "discord",
            },
        )
