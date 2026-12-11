import json
import pytest
from aiohttp import web

from fcfinance.formatting import (
    build_audit_embed,
    build_log_confirmation_embed,
    build_members_embed,
    build_overview_embed,
    build_recent_embed,
    build_submarines_embed,
)
from fcfinance.models import TransactionInput
from fcfinance.server_api import (
    CompanyLedgerServerClient,
    ServerApiError,
    ServerNotConfiguredError,
    validate_server_url,
)


async def _start_mock_server():
    received_headers = []
    received_bodies = []

    async def handle_health(_req):
        return web.json_response({"status": "ok", "version": "0.1.0", "db": "ok"})

    async def handle_overview(req):
        received_headers.append(req.headers.get("Authorization"))
        if req.headers.get("Authorization") != "Bearer cl_bot_secret":
            return web.json_response({"error": "invalid or revoked api key"}, status=401)
        return web.json_response(
            {
                "fc_name": "Starlight FC",
                "world": "Tonberry",
                "total_records": 12,
                "last_transaction_date": "2026-12-11",
                "total_assets_gil": 15_000_000,
                "chest_balance_gil": 14_000_000,
                "member_deposits_gil": 20_000_000,
                "outstanding_loans_gil": 1_000_000,
                "operating_income_gil": 500_000,
                "operating_expense_gil": 5_500_000,
                "net_operating_gil": -5_000_000,
                "housing_sub_net_gil": 5_000_000,
                "reconciliation_ok": True,
                "latest_audit": {
                    "audit_date": "2026-12-11",
                    "audited_by": "nedyaR Sol",
                    "actual_gil": 14_000_000,
                    "expected_gil": 14_000_000,
                    "variance_gil": 0,
                    "status": "Matched",
                    "notes": "Exact",
                },
            }
        )

    async def handle_members(_req):
        return web.json_response(
            {
                "total": {
                    "name": "TOTAL",
                    "total_deposit_gil": 20_000_000,
                    "share_percent": 100.0,
                    "deposit_count": 4,
                    "last_deposit": "2026-12-01",
                    "borrowed_gil": 1_000_000,
                    "repaid_gil": 0,
                    "arrears_gil": 1_000_000,
                    "status": "Has Arrears",
                },
                "members": [
                    {
                        "name": "Ando Ryuuu",
                        "total_deposit_gil": 5_000_000,
                        "share_percent": 25.0,
                        "deposit_count": 1,
                        "last_deposit": "2026-12-01",
                        "borrowed_gil": 1_000_000,
                        "repaid_gil": 0,
                        "arrears_gil": 1_000_000,
                        "status": "Has Arrears",
                    }
                ],
                "active_loans": [
                    {
                        "member": "Ando Ryuuu",
                        "principal_gil": 1_000_000,
                        "due_date": "2026-12-10",
                        "overdue_days": 1,
                        "total_owed_gil": 1_100_000,
                    }
                ],
            }
        )

    async def handle_submarines(_req):
        return web.json_response(
            {
                "roi": {
                    "capex_gil": 4_000_000,
                    "revenue_gil": 1_000_000,
                    "net_profit_gil": -3_000_000,
                    "roi_percent": 25.0,
                    "expense_entries": 2,
                    "income_entries": 2,
                },
                "fleet": [
                    {
                        "slot_index": 1,
                        "name": "Nebula",
                        "rank": 120,
                        "build_code": "W+S+C+C+",
                        "route_code": "JORZ",
                        "return_time_unix": 0,
                        "est_gil_per_cycle": 450_000,
                        "notes": "Primary",
                    }
                ],
                "stock": {
                    "total_mrm": 480,
                    "full_repairs_left": 20,
                    "total_ceruleum": 999,
                    "fc_credits": 50_000,
                    "captured_at": "2026-12-11T09:00:00Z",
                    "captured_by": "nedyaR Sol",
                    "restock_status": "Stock OK",
                },
            }
        )

    async def handle_transactions(req):
        if req.method == "GET":
            return web.json_response(
                {
                    "items": [
                        {
                            "tx_date": "2026-12-11",
                            "kind": "income",
                            "category": "Submarine / Workshop",
                            "scope": "operating",
                            "member_name": "",
                            "amount_gil": 450_000,
                            "chest_flow_gil": 450_000,
                            "asset_impact_gil": 450_000,
                            "chest_balance_gil": 14_000_000,
                            "details": "OJ salvage",
                            "created_at": "2026-12-11T09:00:00Z",
                        }
                    ]
                }
            )
        body = await req.json()
        received_bodies.append(body)
        return web.json_response({"id": 99, **body}, status=201)

    async def handle_audits(req):
        body = await req.json()
        received_bodies.append(body)
        return web.json_response(
            {
                "audit_date": body["audit_date"],
                "audited_by": body["audited_by"],
                "actual_gil": body["actual_gil"],
                "expected_gil": 14_000_000,
                "variance_gil": body["actual_gil"] - 14_000_000,
                "status": "Matched" if body["actual_gil"] == 14_000_000 else "Variance",
                "notes": body["notes"],
            },
            status=201,
        )

    app = web.Application()
    app.router.add_get("/api/v1/health", handle_health)
    app.router.add_get("/api/v1/overview", handle_overview)
    app.router.add_get("/api/v1/members", handle_members)
    app.router.add_get("/api/v1/submarines", handle_submarines)
    app.router.add_get("/api/v1/transactions", handle_transactions)
    app.router.add_post("/api/v1/transactions", handle_transactions)
    app.router.add_post("/api/v1/audits", handle_audits)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}", received_headers, received_bodies


def test_validate_server_url():
    assert validate_server_url("https://ledger.example.com/") == "https://ledger.example.com"
    with pytest.raises(ValueError):
        validate_server_url("ftp://example.com")
    with pytest.raises(ValueError):
        validate_server_url("")


@pytest.mark.asyncio
async def test_server_client_requires_url_and_key():
    client = CompanyLedgerServerClient("", "")
    with pytest.raises(ServerNotConfiguredError):
        await client.check_health()

    no_key = CompanyLedgerServerClient("http://127.0.0.1:8080", "")
    with pytest.raises(ServerNotConfiguredError):
        await no_key.fetch_overview()
    await client.close()
    await no_key.close()


@pytest.mark.asyncio
async def test_server_client_reads_and_formats_all_endpoints():
    runner, base_url, headers, bodies = await _start_mock_server()
    client = CompanyLedgerServerClient(base_url, "cl_bot_secret")
    try:
        health = await client.check_health()
        assert health["status"] == "ok"

        ov, fc_name = await client.fetch_overview()
        assert fc_name == "Starlight FC"
        assert ov.chest_balance == "14,000,000"
        assert ov.audit_status == "Matched"
        assert headers[0] == "Bearer cl_bot_secret"
        ov_embed = build_overview_embed(ov, "", fc_name=fc_name, dashboard_url=base_url)
        assert ov_embed.title == "Starlight FC — Free Company Treasury"
        assert ov_embed.url == base_url

        total, members, loans = await client.fetch_members()
        assert total is not None and total.status == "Has Arrears"
        assert len(members) == 1 and members[0].share == "25.0%"
        assert len(loans) == 1 and loans[0].total_owed == "1,100,000"
        mem_embed = build_members_embed(total, members, loans, "", fc_name=fc_name, dashboard_url=base_url)
        assert mem_embed.url == base_url

        fleet = await client.fetch_submarines()
        assert fleet.roi == "25.0%"
        assert fleet.slots[0].name == "Nebula"
        assert fleet.stock.full_repairs_left == "20"
        sub_embed = build_submarines_embed(fleet, "", fc_name=fc_name, dashboard_url=base_url)
        assert sub_embed.url == base_url

        entries = await client.fetch_ledger()
        assert len(entries) == 1
        assert entries[0].chest_flow == "+450,000"
        rec_embed = build_recent_embed(entries, 10, "", fc_name=fc_name, dashboard_url=base_url)
        assert rec_embed.url == base_url

        audit = await client.record_chest_audit(14_000_000, "nedyaR Sol", "Nightly", "2026-12-11")
        assert audit.variance == 0
        audit_embed = build_audit_embed(audit, "", dashboard_url=base_url)
        assert "CompanyLedger-Server" in audit_embed.description

        tx = TransactionInput(
            kind="income",
            amount=450_000,
            date_str="2026-12-11",
            category="Submarine / Workshop",
            details="OJ salvage",
        )
        await client.append_transaction(tx)
        assert bodies[-1]["source"] == "discord"
        tx_embed = build_log_confirmation_embed(tx, "", dashboard_url=base_url)
        assert tx_embed.url == base_url
    finally:
        await client.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_server_client_error_does_not_leak_api_key():
    runner, base_url, _, _ = await _start_mock_server()
    secret = "cl_ultra_secret_bot_token"
    client = CompanyLedgerServerClient(base_url, secret)
    try:
        with pytest.raises(ServerApiError) as exc_info:
            await client.fetch_overview()
        msg = str(exc_info.value)
        assert "HTTP 401" in msg
        assert secret not in msg
    finally:
        await client.close()
        await runner.cleanup()
