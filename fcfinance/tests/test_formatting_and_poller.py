from fcfinance.formatting import (
    COLOR_AMBER,
    COLOR_BLUE,
    COLOR_GREEN,
    COLOR_RED,
    build_audit_embed,
    build_discord_link_embed,
    build_discord_profile_embed,
    build_log_confirmation_embed,
    build_members_embed,
    build_new_transaction_embed,
    build_overview_embed,
    build_pending_submission_alert_embed,
    build_resources_embed,
    build_stock_update_embed,
    build_submarine_return_alert_embed,
    build_submission_created_embed,
    build_submissions_embed,
)
from fcfinance.models import (
    ActiveLoan,
    AuditResult,
    ChestResourceItem,
    DiscordProfileBinding,
    LedgerEntry,
    OverviewSnapshot,
    PendingSubmissionItem,
    SubmarineSlot,
    TransactionInput,
)
from fcfinance.models import MemberSummary
from fcfinance.poller import (
    diff_new_entries,
    diff_new_submissions,
    diff_returning_submarines,
)


def _entry(date: str, submitted: str, tx_type: str = "Income", amount: str = "450,000") -> LedgerEntry:
    return LedgerEntry(
        date=date,
        tx_type=tx_type,
        category="Submarine / Workshop",
        scope="Operating",
        member="",
        amount=amount,
        chest_flow=f"+{amount}",
        asset_impact=f"+{amount}",
        chest_balance="12,950,000",
        details="Voyage salvage",
        submitted=submitted,
    )


def test_poller_seeds_without_spam_on_cold_start_then_emits_only_new_entries():
    e1 = _entry("2026-12-01", "2026-12-01 10:00:00")
    e2 = _entry("2026-12-02", "2026-12-02 10:00:00")
    e3 = _entry("2026-12-03", "2026-12-03 10:00:00", tx_type="Expense", amount="50,000")

    emitted_cold, seen = diff_new_entries([e1, e2], [], initialized=False)
    assert emitted_cold == []
    assert len(seen) == 2

    emitted_same, seen2 = diff_new_entries([e1, e2], seen, initialized=True)
    assert emitted_same == []
    assert seen2 == seen

    emitted_new, seen3 = diff_new_entries([e1, e2, e3], seen2, initialized=True)
    assert emitted_new == [e3]
    assert len(seen3) == 3


def test_audit_embed_color_reflects_variance():
    matched = build_audit_embed(
        AuditResult("2026-12-10", "Tataru Taru", 12_500_000, 12_500_000, 0, "Matched ✓", ""),
        dashboard_url="https://ledger.example.com",
    )
    assert matched.color == COLOR_GREEN
    assert matched.url == "https://ledger.example.com"

    mismatch = build_audit_embed(
        AuditResult("2026-12-10", "Tataru Taru", 12_000_000, 12_500_000, -500_000, "Variance", "Missing receipt"),
        dashboard_url="https://ledger.example.com",
    )
    assert mismatch.color == COLOR_AMBER
    assert any(f.name == "Variance" and "-500,000 Gil" in f.value for f in mismatch.fields)


def test_transaction_and_overview_embeds():
    inc_embed = build_new_transaction_embed(
        _entry("2026-12-01", "10:00", tx_type="Income"),
        dashboard_url="https://ledger.example.com",
    )
    exp_embed = build_new_transaction_embed(
        _entry("2026-12-01", "10:00", tx_type="Expense"),
        dashboard_url="https://ledger.example.com",
    )
    assert inc_embed.color == COLOR_GREEN
    assert exp_embed.color == COLOR_RED

    ov = build_overview_embed(
        OverviewSnapshot(
            metadata="Records: 69",
            total_assets="12,500,000",
            chest_balance="12,500,000",
            member_deposits="50,000,000",
            outstanding_loans="0",
            operating_income="6,175,595",
            operating_expense="43,675,595",
            net_operating="-37,500,000",
            housing_sub_net="31,584,545",
            reconciliation_summary="Member Deposits: 50,000,000",
        ),
        fc_name="Seventh Dawn",
        dashboard_url="https://ledger.example.com",
    )
    assert ov.color == COLOR_BLUE
    assert ov.title == "Seventh Dawn — Free Company Treasury"
    assert ov.url == "https://ledger.example.com"


def test_overview_savings_goal_and_new_embeds():
    ov = build_overview_embed(
        OverviewSnapshot(
            metadata="Records: 10",
            total_assets="25,000,000",
            chest_balance="25,000,000",
            member_deposits="25,000,000",
            outstanding_loans="0",
            operating_income="0",
            operating_expense="0",
            net_operating="0",
            housing_sub_net="0",
            reconciliation_summary="Reconciled",
            savings_goal_name="Large Mansion",
            savings_goal_gil=50_000_000,
            chest_balance_raw=25_000_000,
            pending_submissions=2,
        )
    )
    assert any("Goal: Large Mansion" == f.name and "50.0%" in f.value for f in ov.fields)
    assert any("Pending Submissions" == f.name and "2" in f.value for f in ov.fields)

    res_embed = build_resources_embed(
        [ChestResourceItem(1, "Thavnairian Onion", "Gardening", 5, 20, "pcs", "Tab 1", "", "2026-12-13")]
    )
    assert "Thavnairian Onion" in res_embed.description and "Low" in res_embed.description

    subm = PendingSubmissionItem(7, "Krile", "2026-12-13", "deposit", "", "Krile", 500_000, "Dues", "pending")
    subms_embed = build_submissions_embed([subm])
    assert "#7" in subms_embed.description
    alert_embed = build_pending_submission_alert_embed(subm)
    assert any("#7" in f.value for f in alert_embed.fields)

    stk_embed = build_stock_update_embed(
        {"stock": {"total_mrm": 120, "full_repairs_left": 5, "total_ceruleum": 300, "fc_credits": 50000, "restock_status": "Low Stock"}}
    )
    assert stk_embed.color == COLOR_AMBER

    slot = SubmarineSlot("Sub 1", "Syldra", "110", "S+S+U+C", "OJ", "Ready!", "450,000", "", return_time_unix=100)
    ret_embed = build_submarine_return_alert_embed(slot)
    assert "Syldra" in ret_embed.description


def test_discord_binding_and_submission_created_embeds():
    profile = DiscordProfileBinding(
        bound=True,
        subject="user:2",
        user_id=2,
        username="krile",
        character_name="Krile Baldesion",
        role="officer",
        is_active=True,
        discord_user_id="111222333444555666",
        discord_username="krile_dc",
        total_deposit="5,000,000",
        share="25.0%",
        deposit_count="3",
        arrears="250,000",
        active_loans=(ActiveLoan("Krile Baldesion", "250,000", "2026-12-20", "0", "250,000"),),
        pending_submissions=1,
        total_withdrawn="1,200,000",
        recent_transactions=(_entry("2026-12-13", "10:00", tx_type="Deposit", amount="500,000"),),
    )
    link_embed = build_discord_link_embed(profile, dashboard_url="https://ledger.example.com")
    assert link_embed.color == COLOR_GREEN
    assert any("Krile Baldesion" in f.value for f in link_embed.fields)

    me_embed = build_discord_profile_embed(profile, dashboard_url="https://ledger.example.com")
    assert "Krile Baldesion" in me_embed.title
    assert any(f.name == "Bank Balance" and "5,000,000 Gil" in f.value and "1,200,000 Gil" in f.value for f in me_embed.fields)
    assert any(f.name == "Active Loans" for f in me_embed.fields)

    mem_embed = build_members_embed(
        None,
        [MemberSummary("Krile Baldesion", "5,000,000", "100.0%", "3", "2026-12-13", "0", "0", "0", "Clear", withdrawn="1,200,000")],
        [],
    )
    assert any("Withdrawn: 1,200,000" in f.value for f in mem_embed.fields)

    wd_embed = build_log_confirmation_embed(
        TransactionInput(kind="withdrawal", amount=250_000, date_str="2026-12-16", member="Krile Baldesion")
    )
    assert wd_embed.title == "Logged Member Withdrawal"
    assert wd_embed.color == COLOR_AMBER

    subm = PendingSubmissionItem(12, "Krile Baldesion", "2026-12-16", "deposit", "", "Krile Baldesion", 500_000, "Dues", "pending")
    created_embed = build_submission_created_embed(subm, dashboard_url="https://ledger.example.com")
    assert created_embed.color == COLOR_AMBER
    assert "#12" in created_embed.title


def test_poller_diff_returning_submarines_and_submissions():
    now = 1_700_000_000
    s1 = SubmarineSlot("Sub 1", "Syldra", "100", "S+S+U+C", "OJ", "Ready!", "0", "", return_time_unix=now - 10)
    s2 = SubmarineSlot("Sub 2", "Altair", "100", "S+S+U+C", "OJ", "2h 00m", "0", "", return_time_unix=now + 7200)

    emitted_cold, seen_subs = diff_returning_submarines([s1, s2], now, [], initialized=False)
    assert emitted_cold == []
    assert seen_subs == ["Sub 1:" + str(now - 10)]

    emitted_again, _ = diff_returning_submarines([s1, s2], now, seen_subs, initialized=True)
    assert emitted_again == []

    emitted_ready, seen_subs2 = diff_returning_submarines([s1, s2], now + 8000, seen_subs, initialized=True)
    assert emitted_ready == [s2]
    assert len(seen_subs2) == 2

    p1 = PendingSubmissionItem(1, "Alpha", "2026-12-13", "deposit", "", "Alpha", 1000, "", "pending")
    p2 = PendingSubmissionItem(2, "Beta", "2026-12-13", "deposit", "", "Beta", 2000, "", "pending")
    cold_subm, seen_ids = diff_new_submissions([p1], [], initialized=False)
    assert cold_subm == [] and seen_ids == [1]

    new_subm, seen_ids2 = diff_new_submissions([p1, p2], seen_ids, initialized=True)
    assert new_subm == [p2] and seen_ids2 == [1, 2]


def test_pure_fcfinance_modules_have_no_discord_or_redbot_imports():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in ("models.py", "server_api.py", "formatting.py", "poller.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"), filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in ("discord", "redbot"), f"{name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in ("discord", "redbot"), f"{name} imports {node.module}"
