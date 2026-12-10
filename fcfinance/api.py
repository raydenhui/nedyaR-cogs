from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Optional, Sequence
from urllib.parse import quote, urlencode

import aiohttp

from .auth import GoogleTokenProvider, SheetsAuthError
from .models import (
    ActiveLoan,
    AuditResult,
    FORM_RECORD_SHEET,
    LEDGER_SHEET,
    LedgerEntry,
    MEMBERS_SHEET,
    MemberSummary,
    OVERVIEW_SHEET,
    OverviewSnapshot,
    SUBMARINES_SHEET,
    SubmarineFleetSnapshot,
    TransactionInput,
    build_form_record_row,
    normalize_date_iso,
    parse_gil,
    parse_ledger,
    parse_members,
    parse_overview,
    parse_submarines,
)

log = logging.getLogger("red.nedyar.fcfinance")

SHEETS_BASE_URL = "https://sheets.googleapis.com/v4/spreadsheets"


class SheetsNotConfiguredError(Exception):
    """Raised when spreadsheet or credentials are missing."""


class SheetsApiError(Exception):
    """Raised when the Google Sheets API returns an error."""


class GoogleSheetsClient:
    """Async Google Sheets v4 API client backed by aiohttp and Service Account OAuth2."""

    def __init__(self, credentials_json: Optional[str], timeout_seconds: int = 30):
        self._token_provider = GoogleTokenProvider(credentials_json)
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_lock = asyncio.Lock()

    @property
    def is_authenticated(self) -> bool:
        return self._token_provider.is_configured

    @property
    def service_account_email(self) -> Optional[str]:
        return self._token_provider.service_account_email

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

    async def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        session = await self._get_session()
        if not self._token_provider.is_configured:
            raise SheetsNotConfiguredError("Service Account credentials are not configured.")

        try:
            token = await self._token_provider.get_token(session)
        except SheetsAuthError:
            raise

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        async with session.request(
            method, url, headers=headers, timeout=self._timeout, **kwargs
        ) as resp:
            if resp.status >= 400:
                detail = ""
                with contextlib.suppress(Exception):
                    payload = await resp.json(content_type=None)
                    if isinstance(payload, dict):
                        err = payload.get("error")
                        if isinstance(err, dict):
                            detail = err.get("message") or ""
                        elif isinstance(err, str):
                            detail = err
                raise SheetsApiError(
                    f"HTTP {resp.status}{': ' + detail if detail else ''}"
                )
            return await resp.json(content_type=None)

    async def get_spreadsheet_meta(self, spreadsheet_id: str) -> dict[str, Any]:
        """Fetch spreadsheet title and sheet tab titles."""
        url = (
            f"{SHEETS_BASE_URL}/{quote(spreadsheet_id, safe='')}"
            "?fields=properties.title,sheets.properties.title"
        )
        data = await self._request("GET", url)
        title = (data.get("properties") or {}).get("title", "Unknown")
        tabs = [
            s.get("properties", {}).get("title", "")
            for s in (data.get("sheets") or [])
            if s.get("properties", {}).get("title")
        ]
        return {"title": title, "tabs": tabs}

    async def batch_get(
        self,
        spreadsheet_id: str,
        ranges: Sequence[str],
    ) -> list[list[list[str]]]:
        """Fetch multiple A1 ranges in one values:batchGet call, aligned to input order."""
        query = urlencode([("ranges", r) for r in ranges])
        url = f"{SHEETS_BASE_URL}/{quote(spreadsheet_id, safe='')}/values:batchGet?{query}"
        data = await self._request("GET", url)
        value_ranges = data.get("valueRanges") or []
        results: list[list[list[str]]] = []
        for idx in range(len(ranges)):
            if idx < len(value_ranges):
                results.append(value_ranges[idx].get("values") or [])
            else:
                results.append([])
        return results

    async def fetch_overview(self, spreadsheet_id: str) -> OverviewSnapshot:
        ranges = [
            f"'{OVERVIEW_SHEET}'!B3:I11",
            f"'{OVERVIEW_SHEET}'!B58:H58",
            f"'{OVERVIEW_SHEET}'!F39:I41",
        ]
        kpis, audit, recon = await self.batch_get(spreadsheet_id, ranges)
        return parse_overview(kpis, audit, recon)

    async def fetch_members(
        self, spreadsheet_id: str
    ) -> tuple[Optional[MemberSummary], list[MemberSummary], list[ActiveLoan]]:
        ranges = [
            f"'{MEMBERS_SHEET}'!A6:I18",
            f"'{MEMBERS_SHEET}'!E22:I26",
        ]
        summary, loans = await self.batch_get(spreadsheet_id, ranges)
        return parse_members(summary, loans)

    async def fetch_submarines(self, spreadsheet_id: str) -> SubmarineFleetSnapshot:
        ranges = [
            f"'{SUBMARINES_SHEET}'!A6:H7",
            f"'{SUBMARINES_SHEET}'!A11:H15",
            f"'{SUBMARINES_SHEET}'!A19:G19",
        ]
        kpi, roster, stock = await self.batch_get(spreadsheet_id, ranges)
        return parse_submarines(kpi, roster, stock)

    async def fetch_ledger(self, spreadsheet_id: str) -> list[LedgerEntry]:
        ranges = [f"'{LEDGER_SHEET}'!A4:K500"]
        (rows,) = await self.batch_get(spreadsheet_id, ranges)
        return parse_ledger(rows)

    async def record_chest_audit(
        self,
        spreadsheet_id: str,
        actual_gil: int,
        audited_by: str,
        notes: str = "",
        audit_date: Optional[str] = None,
    ) -> AuditResult:
        """Write only the yellow manual input cells (B58:D58, H58), then read back E58:G58."""
        date_iso = normalize_date_iso(audit_date)
        url = f"{SHEETS_BASE_URL}/{quote(spreadsheet_id, safe='')}/values:batchUpdate"
        payload = {
            "valueInputOption": "USER_ENTERED",
            "data": [
                {
                    "range": f"'{OVERVIEW_SHEET}'!B58:D58",
                    "values": [[date_iso, audited_by.strip(), actual_gil]],
                },
                {
                    "range": f"'{OVERVIEW_SHEET}'!H58:H58",
                    "values": [[notes.strip()]],
                },
            ],
        }
        await self._request("POST", url, json=payload)

        # Read back row 58 so formula-computed expected balance, variance, and status reflect immediately
        (audit_rows,) = await self.batch_get(spreadsheet_id, [f"'{OVERVIEW_SHEET}'!B58:H58"])
        row = audit_rows[0] if audit_rows else []

        expected_val: Optional[int] = None
        variance_val: Optional[int] = None
        if len(row) > 3 and row[3]:
            with contextlib.suppress(ValueError):
                expected_val = parse_gil(row[3])
        if len(row) > 4 and row[4]:
            with contextlib.suppress(ValueError):
                variance_val = parse_gil(row[4])
        elif expected_val is not None:
            variance_val = actual_gil - expected_val

        status = str(row[5]).strip() if len(row) > 5 and row[5] else (
            "Matched ✓" if variance_val == 0 else "Variance Detected"
        )
        return AuditResult(
            audit_date=date_iso,
            audited_by=audited_by.strip(),
            actual_gil=actual_gil,
            expected_gil=expected_val,
            variance=variance_val,
            status=status,
            notes=notes.strip(),
        )

    async def append_transaction(
        self,
        spreadsheet_id: str,
        tx: TransactionInput,
        timestamp_str: Optional[str] = None,
    ) -> dict[str, Any]:
        """Append a 27-column record to FormRecord(Current)!A:AA."""
        row = build_form_record_row(tx, timestamp_str=timestamp_str)
        target_range = quote(f"'{FORM_RECORD_SHEET}'!A:AA", safe="!:'")
        url = (
            f"{SHEETS_BASE_URL}/{quote(spreadsheet_id, safe='')}/values/{target_range}:append"
            "?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS"
        )
        return await self._request("POST", url, json={"values": [row]})

    async def update_submarines(
        self,
        spreadsheet_id: str,
        fleet_rows: Sequence[Sequence[Any]],
        mrm_stock: Optional[int] = None,
        ceruleum_tanks: Optional[int] = None,
        fc_credits: Optional[int] = None,
        checked_by: str = "",
        checked_date: Optional[str] = None,
    ) -> dict[str, Any]:
        """Update editable fleet roster (B11:H14) and consumables cells (A19, C19:F19)."""
        data: list[dict[str, Any]] = []
        if fleet_rows:
            data.append(
                {
                    "range": f"'{SUBMARINES_SHEET}'!B11:H14",
                    "values": [list(r) for r in fleet_rows[:4]],
                }
            )
        if mrm_stock is not None:
            data.append({"range": f"'{SUBMARINES_SHEET}'!A19:A19", "values": [[mrm_stock]]})
        if any(v is not None for v in (ceruleum_tanks, fc_credits)) or checked_by:
            date_iso = normalize_date_iso(checked_date)
            data.append(
                {
                    "range": f"'{SUBMARINES_SHEET}'!C19:F19",
                    "values": [
                        [
                            ceruleum_tanks if ceruleum_tanks is not None else "",
                            fc_credits if fc_credits is not None else "",
                            date_iso,
                            checked_by.strip(),
                        ]
                    ],
                }
            )
        if not data:
            return {}
        url = f"{SHEETS_BASE_URL}/{quote(spreadsheet_id, safe='')}/values:batchUpdate"
        return await self._request(
            "POST",
            url,
            json={"valueInputOption": "USER_ENTERED", "data": data},
        )
