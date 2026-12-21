from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Optional
from urllib.parse import urlparse

import aiohttp

from .models import (
    AuditResult,
    BudgetFundSummary,
    ChestResourceItem,
    ConsumablesStock,
    DiscordProfileBinding,
    LedgerEntry,
    MemberSummary,
    OverviewSnapshot,
    PendingSubmissionItem,
    SubmarineFleetSnapshot,
    SubmarineSlot,
    TransactionInput,
    format_gil,
    format_return_countdown,
    normalize_date_iso,
)

log = logging.getLogger("red.nedyar.fcfinance")


class ServerNotConfiguredError(Exception):
    """Raised when CompanyLedger-Server URL or API key is missing."""


class ServerApiError(Exception):
    """Raised when CompanyLedger-Server returns an HTTP or payload error."""

    def __init__(self, message: str, *, status_code: int = 0):
        super().__init__(message)
        self.status_code = status_code


def validate_server_url(raw_url: str) -> str:
    """Validate and normalize a CompanyLedger-Server base URL."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("Server URL cannot be empty.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Server URL must start with http:// or https://.")
    return cleaned


_format_return_unix = format_return_countdown


class CompanyLedgerServerClient:
    """Async REST API client for CompanyLedger-Server (/api/v1)."""

    def __init__(
        self,
        server_url: Optional[str],
        api_key: Optional[str],
        timeout_seconds: int = 20,
        *,
        fc_id: Optional[str] = None,
    ):
        self._base_url = server_url.strip().rstrip("/") if server_url else ""
        self._api_key = api_key.strip() if api_key else ""
        self._fc_id = (fc_id or "").strip()
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def fc_id(self) -> str:
        return self._fc_id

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
        if self._fc_id:
            headers["X-FC-ID"] = self._fc_id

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
                    f"HTTP {resp.status}{': ' + detail if detail else ''}",
                    status_code=resp.status,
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
        chest_raw = int(data.get("chest_balance_gil") or 0)
        modules = data.get("modules") if isinstance(data.get("modules"), dict) else {}
        member_banking_enabled = bool(modules.get("member_banking", True))
        member_shares_enabled = bool(modules.get("member_shares", True))
        budget_funds = tuple(
            BudgetFundSummary(
                name=str(f.get("name") or "Fund"),
                target_gil=int(f.get("target_gil") or 0),
                current_gil=int(f.get("current_gil") or 0),
                progress_percent=float(f.get("progress_percent") or 0.0),
                mode=str(f.get("mode") or "net_balance"),
            )
            for f in (data.get("budget_funds") or [])
            if isinstance(f, dict)
        )
        snap = OverviewSnapshot(
            metadata=metadata,
            total_assets=format_gil(int(data.get("total_assets_gil") or 0)),
            chest_balance=format_gil(chest_raw),
            member_deposits=format_gil(int(data.get("member_deposits_gil") or 0)),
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
            savings_goal_name=str(data.get("savings_goal_name") or ""),
            savings_goal_gil=int(data.get("savings_goal_gil") or 0),
            chest_balance_raw=chest_raw,
            pending_submissions=int(data.get("pending_submissions_count") or 0),
            preset=str(data.get("preset") or ""),
            privacy_mode=str(data.get("privacy_mode") or "open"),
            redacted=bool(data.get("redacted", False)),
            member_banking_enabled=member_banking_enabled,
            member_shares_enabled=member_shares_enabled,
            budget_funds=budget_funds,
        )
        return snap, fc_name

    async def fetch_categories(self) -> tuple[list[str], list[str]]:
        data = await self._request("GET", "/api/v1/categories")
        income: list[str] = []
        expense: list[str] = []
        for item in data.get("items") or []:
            if not isinstance(item, dict) or item.get("is_archived"):
                continue
            name = str(item.get("name") or "").strip()
            kind = str(item.get("kind") or "").strip().lower()
            if not name:
                continue
            if kind == "income":
                income.append(name)
            elif kind == "expense":
                expense.append(name)
        return income, expense

    async def fetch_fcs(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/v1/fcs")
        return [item for item in (data.get("items") or []) if isinstance(item, dict)]

    async def fetch_members(
        self,
    ) -> tuple[Optional[MemberSummary], list[MemberSummary]]:
        data = await self._request("GET", "/api/v1/members")

        def _to_member(item: dict[str, Any]) -> MemberSummary:
            return MemberSummary(
                name=str(item.get("name") or "-"),
                total_deposit=format_gil(int(item.get("total_deposit_gil") or 0)),
                share=f"{float(item.get('share_percent') or 0.0):.1f}%",
                deposit_count=str(int(item.get("deposit_count") or 0)),
                last_deposit=str(item.get("last_deposit") or "-"),
                withdrawn=format_gil(int(item.get("total_withdrawn_gil") or 0)),
            )

        total_raw = data.get("total")
        total = _to_member(total_raw) if isinstance(total_raw, dict) else None

        members = [
            _to_member(item)
            for item in (data.get("members") or [])
            if isinstance(item, dict)
        ]

        return total, members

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
            ret_unix = int(sub.get("return_time_unix") or 0)
            fleet_est += est
            slots.append(
                SubmarineSlot(
                    slot=f"Sub {slot_num}",
                    name=str(sub.get("name") or f"Sub {slot_num}"),
                    rank=str(int(sub.get("rank") or 0)),
                    build=str(sub.get("build_code") or "-"),
                    route=str(sub.get("route_code") or "-"),
                    status=format_return_countdown(ret_unix, now_ts),
                    est_gil_per_cycle=format_gil(est),
                    notes=str(sub.get("notes") or ""),
                    return_time_unix=ret_unix,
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

    @staticmethod
    def _to_ledger_entry(item: dict[str, Any]) -> LedgerEntry:
        return LedgerEntry(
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

    async def fetch_ledger(self, limit: int = 500) -> list[LedgerEntry]:
        data = await self._request(
            "GET", f"/api/v1/transactions?limit={limit}&order=asc"
        )
        return [
            self._to_ledger_entry(item)
            for item in (data.get("items") or [])
            if isinstance(item, dict)
        ]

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

    async def append_transaction(
        self, tx: TransactionInput, *, created_by: str = ""
    ) -> dict[str, Any]:
        kind = tx.kind.lower()
        if kind == "withdraw":
            kind = "withdrawal"
        payload: dict[str, Any] = {
            "kind": kind,
            "category": tx.category,
            "member_name": tx.member.strip(),
            "amount_gil": tx.amount,
            "tx_date": normalize_date_iso(tx.date_str),
            "details": tx.details.strip(),
            "source": "discord",
        }
        if created_by.strip():
            payload["created_by"] = created_by.strip()
        return await self._request("POST", "/api/v1/transactions", json=payload)

    async def upsert_submarine_slot(
        self,
        slot: int,
        *,
        name: str,
        rank: int = 1,
        build_code: str = "-",
        route_code: str = "-",
        duration_minutes: int = 0,
        notes: str = "",
    ) -> dict[str, Any]:
        return await self._request(
            "PUT",
            f"/api/v1/submarines/{int(slot)}",
            json={
                "name": name.strip(),
                "rank": max(0, int(rank)),
                "build_code": build_code.strip() or "-",
                "route_code": route_code.strip() or "-",
                "duration_minutes": max(0, int(duration_minutes)),
                "notes": notes.strip(),
            },
        )

    async def record_manual_voyage(
        self,
        slot: int,
        *,
        route_code: str = "",
        salvage_gil: int = 0,
        loot_summary: str = "",
        log_income: bool = True,
        next_duration_minutes: int = 0,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/v1/submarines/{int(slot)}/voyage",
            json={
                "route_code": route_code.strip(),
                "salvaged_accessories_gil": max(0, int(salvage_gil)),
                "total_vendor_gil": max(0, int(salvage_gil)),
                "loot_summary": loot_summary.strip(),
                "log_income": bool(log_income),
                "next_duration_minutes": max(0, int(next_duration_minutes)),
            },
        )

    async def update_stock(
        self,
        *,
        chest_mrm: Optional[int] = None,
        bag_mrm: Optional[int] = None,
        chest_ceruleum: Optional[int] = None,
        bag_ceruleum: Optional[int] = None,
        fc_credits: Optional[int] = None,
        delta_mrm: int = 0,
        delta_ceruleum: int = 0,
        expense_gil: int = 0,
        captured_by: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "delta_mrm": int(delta_mrm),
            "delta_ceruleum": int(delta_ceruleum),
            "expense_gil": max(0, int(expense_gil)),
            "captured_by": captured_by.strip(),
        }
        if chest_mrm is not None:
            payload["chest_mrm"] = max(0, int(chest_mrm))
        if bag_mrm is not None:
            payload["bag_mrm"] = max(0, int(bag_mrm))
        if chest_ceruleum is not None:
            payload["chest_ceruleum"] = max(0, int(chest_ceruleum))
        if bag_ceruleum is not None:
            payload["bag_ceruleum"] = max(0, int(bag_ceruleum))
        if fc_credits is not None:
            payload["fc_credits"] = max(0, int(fc_credits))
        return await self._request("POST", "/api/v1/stock", json=payload)

    @staticmethod
    def _to_resource(item: dict[str, Any]) -> ChestResourceItem:
        return ChestResourceItem(
            id=int(item.get("id") or 0),
            name=str(item.get("name") or ""),
            category=str(item.get("category") or "General"),
            quantity=int(item.get("quantity") or 0),
            target_quantity=int(item.get("target_quantity") or 0),
            unit=str(item.get("unit") or "pcs"),
            chest_tab=str(item.get("chest_tab") or ""),
            notes=str(item.get("notes") or ""),
            updated_at=str(item.get("updated_at") or ""),
        )

    async def fetch_resources(self) -> list[ChestResourceItem]:
        data = await self._request("GET", "/api/v1/resources")
        return [
            self._to_resource(it)
            for it in (data.get("items") or [])
            if isinstance(it, dict)
        ]

    async def upsert_resource(
        self,
        *,
        name: str,
        category: str = "General",
        quantity: int = 0,
        target_quantity: int = 0,
        unit: str = "pcs",
        chest_tab: str = "",
        notes: str = "",
    ) -> ChestResourceItem:
        data = await self._request(
            "POST",
            "/api/v1/resources",
            json={
                "name": name.strip(),
                "category": category.strip() or "General",
                "quantity": max(0, int(quantity)),
                "target_quantity": max(0, int(target_quantity)),
                "unit": unit.strip() or "pcs",
                "chest_tab": chest_tab.strip(),
                "notes": notes.strip(),
            },
        )
        return self._to_resource(data)

    async def adjust_resource(self, resource_id: int, delta_quantity: int) -> ChestResourceItem:
        data = await self._request(
            "PUT",
            f"/api/v1/resources/{int(resource_id)}",
            json={"delta_quantity": int(delta_quantity)},
        )
        return self._to_resource(data)

    @staticmethod
    def _to_pending_submission(it: dict[str, Any]) -> PendingSubmissionItem:
        return PendingSubmissionItem(
            id=int(it.get("id") or 0),
            submitted_by=str(it.get("submitted_by_name") or "-"),
            tx_date=str(it.get("tx_date") or ""),
            kind=str(it.get("kind") or ""),
            category=str(it.get("category") or ""),
            member_name=str(it.get("member_name") or ""),
            amount_gil=int(it.get("amount_gil") or 0),
            details=str(it.get("details") or ""),
            status=str(it.get("status") or "pending"),
            review_note=str(it.get("review_note") or ""),
        )

    @classmethod
    def _parse_discord_profile(cls, data: dict[str, Any]) -> DiscordProfileBinding:
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        member = summary.get("member") if isinstance(summary.get("member"), dict) else {}
        recent = tuple(
            cls._to_ledger_entry(item)
            for item in (summary.get("recent_transactions") or [])
            if isinstance(item, dict)
        )
        return DiscordProfileBinding(
            bound=bool(data.get("bound", True)),
            subject=str(data.get("subject") or ""),
            user_id=int(data.get("user_id") or 0),
            username=str(data.get("username") or ""),
            character_name=str(data.get("character_name") or ""),
            role=str(data.get("role") or "member"),
            is_active=bool(data.get("is_active", True)),
            discord_user_id=str(data.get("discord_user_id") or ""),
            discord_username=str(data.get("discord_username") or ""),
            total_deposit=format_gil(int(member.get("total_deposit_gil") or 0)),
            share=f"{float(member.get('share_percent') or 0.0):.1f}%",
            deposit_count=str(int(member.get("deposit_count") or 0)),
            total_withdrawn=format_gil(int(member.get("total_withdrawn_gil") or 0)),
            pending_submissions=int(summary.get("pending_submissions") or 0),
            recent_transactions=recent,
        )

    async def fetch_submissions(self, status: str = "pending") -> list[PendingSubmissionItem]:
        q = f"?status={status.strip()}" if status.strip() else ""
        data = await self._request("GET", f"/api/v1/submissions{q}")
        return [
            self._to_pending_submission(it)
            for it in (data.get("items") or [])
            if isinstance(it, dict)
        ]

    async def approve_submission(
        self, submission_id: int, *, reviewed_by: str = ""
    ) -> dict[str, Any]:
        payload = {"reviewed_by": reviewed_by.strip()} if reviewed_by.strip() else {}
        return await self._request(
            "POST", f"/api/v1/submissions/{int(submission_id)}/approve", json=payload
        )

    async def reject_submission(
        self, submission_id: int, review_note: str = "", *, reviewed_by: str = ""
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"review_note": review_note.strip()}
        if reviewed_by.strip():
            payload["reviewed_by"] = reviewed_by.strip()
        return await self._request(
            "POST",
            f"/api/v1/submissions/{int(submission_id)}/reject",
            json=payload,
        )

    async def claim_discord_link(
        self, code: str, discord_user_id: str, discord_username: str = ""
    ) -> DiscordProfileBinding:
        data = await self._request(
            "POST",
            "/api/v1/discord/link/claim",
            json={
                "code": code.strip(),
                "discord_user_id": str(discord_user_id).strip(),
                "discord_username": discord_username.strip(),
            },
        )
        return self._parse_discord_profile(data)

    async def unlink_discord(self, discord_user_id: str) -> dict[str, Any]:
        return await self._request(
            "DELETE", f"/api/v1/discord/links/{str(discord_user_id).strip()}"
        )

    async def fetch_discord_profile(
        self, discord_user_id: str
    ) -> Optional[DiscordProfileBinding]:
        try:
            data = await self._request(
                "GET", f"/api/v1/discord/users/{str(discord_user_id).strip()}"
            )
        except ServerApiError as exc:
            if exc.status_code == 404:
                return None
            raise
        return self._parse_discord_profile(data)

    async def create_discord_submission(
        self, discord_user_id: str, tx: TransactionInput
    ) -> PendingSubmissionItem:
        kind = tx.kind.lower()
        if kind == "withdraw":
            kind = "withdrawal"
        data = await self._request(
            "POST",
            "/api/v1/discord/submissions",
            json={
                "discord_user_id": str(discord_user_id).strip(),
                "kind": kind,
                "category": tx.category,
                "member_name": tx.member.strip(),
                "amount_gil": tx.amount,
                "tx_date": normalize_date_iso(tx.date_str),
                "details": tx.details.strip(),
            },
        )
        return self._to_pending_submission(data)
