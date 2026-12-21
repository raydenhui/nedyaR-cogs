import pytest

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
    diff_returning_submarine_batches,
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
    assert ret_embed.title == "Free Company — Submarine Returned!"
    assert "Syldra" in ret_embed.description
    assert ret_embed.footer == "Log return in Web UI or with /fc sub-return"

    slot2 = SubmarineSlot("Sub 2", "Altair", "115", "W+S+U+C", "J", "Ready!", "420,000", "", return_time_unix=340)
    batch_embed = build_submarine_return_alert_embed(
        [slot, slot2],
        fc_name="Seventh Dawn",
        dashboard_url="https://ledger.example.com",
    )
    assert batch_embed.title == "Seventh Dawn — 2 Submarines Returned!"
    assert "2 submarines" in batch_embed.description
    assert batch_embed.url == "https://ledger.example.com"
    assert "10 minutes" in batch_embed.footer
    assert len(batch_embed.fields) == 2
    assert batch_embed.fields[0].name == "Sub 1: Syldra"
    assert "Route: **OJ**" in batch_embed.fields[0].value
    assert "`S+S+U+C`" in batch_embed.fields[0].value
    assert "<t:100:t>" in batch_embed.fields[0].value
    assert batch_embed.fields[1].name == "Sub 2: Altair"
    assert "Route: **J**" in batch_embed.fields[1].value
    assert "<t:340:t>" in batch_embed.fields[1].value

    with pytest.raises(ValueError):
        build_submarine_return_alert_embed([])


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
    assert not any(f.name == "Active Loans" for f in me_embed.fields)

    mem_embed = build_members_embed(
        None,
        [MemberSummary("Krile Baldesion", "5,000,000", "100.0%", "3", "2026-12-13", withdrawn="1,200,000")],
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


def test_poller_batches_submarines_within_10_minutes_and_waits_for_last():
    base = 1_700_000_000
    s1 = SubmarineSlot("Sub 1", "Syldra", "110", "S+S+U+C", "OJ", "Ready!", "0", "", return_time_unix=base)
    s2 = SubmarineSlot("Sub 2", "Altair", "110", "S+S+U+C", "OJ", "4m", "0", "", return_time_unix=base + 240)

    # First sub finished, second is 4m later -> hold without marking either seen
    batches, seen = diff_returning_submarine_batches([s2, s1], base + 60, [], initialized=True)
    assert batches == []
    assert seen == []

    # After second sub completes -> emit one batch sorted by slot name, mark both seen
    batches2, seen2 = diff_returning_submarine_batches([s2, s1], base + 240, seen, initialized=True)
    assert batches2 == [[s1, s2]]
    assert set(seen2) == {f"Sub 1:{base}", f"Sub 2:{base + 240}"}

    # Subsequent poll emits nothing
    batches3, seen3 = diff_returning_submarine_batches([s2, s1], base + 300, seen2, initialized=True)
    assert batches3 == []
    assert seen3 == seen2


def test_poller_batch_window_boundary_600s_vs_601s():
    base = 1_700_000_000
    s1 = SubmarineSlot("Sub 1", "Syldra", "110", "S+S+U+C", "OJ", "Ready!", "0", "", return_time_unix=base)
    s_exact = SubmarineSlot("Sub 2", "Altair", "110", "S+S+U+C", "OJ", "10m", "0", "", return_time_unix=base + 600)

    held, seen = diff_returning_submarine_batches([s1, s_exact], base, [], initialized=True)
    assert held == [] and seen == []
    emitted, _ = diff_returning_submarine_batches([s1, s_exact], base + 600, seen, initialized=True)
    assert emitted == [[s1, s_exact]]

    s_over = SubmarineSlot("Sub 2", "Altair", "110", "S+S+U+C", "OJ", "10m", "0", "", return_time_unix=base + 601)
    first_only, seen_first = diff_returning_submarine_batches([s1, s_over], base, [], initialized=True)
    assert first_only == [[s1]]
    assert seen_first == [f"Sub 1:{base}"]

    second_later, seen_second = diff_returning_submarine_batches([s1, s_over], base + 601, seen_first, initialized=True)
    assert second_later == [[s_over]]
    assert seen_second == [f"Sub 1:{base}", f"Sub 2:{base + 601}"]


def test_poller_chains_clusters_and_ignores_idle_or_cold_start_upcoming():
    base = 1_700_000_000
    s1 = SubmarineSlot("Sub 1", "Alpha", "110", "S+S+U+C", "OJ", "Ready!", "0", "", return_time_unix=base)
    s2 = SubmarineSlot("Sub 2", "Beta", "110", "S+S+U+C", "OJ", "5m", "0", "", return_time_unix=base + 300)
    s3 = SubmarineSlot("Sub 3", "Gamma", "110", "S+S+U+C", "OJ", "9m", "0", "", return_time_unix=base + 540)
    s4 = SubmarineSlot("Sub 4", "Delta", "110", "S+S+U+C", "OJ", "2h", "0", "", return_time_unix=base + 7200)
    idle = SubmarineSlot("Sub 1", "Idle", "100", "-", "-", "Idle", "0", "", return_time_unix=0)

    # Cold start marks only already-completed subs seen; upcoming subs remain unseen
    cold_batches, cold_seen = diff_returning_submarine_batches([s1, s2, s3, s4, idle], base, [], initialized=False)
    assert cold_batches == []
    assert cold_seen == [f"Sub 1:{base}"]

    # Re-polling after cold start holds s2+s3 (4m apart) until s3 completes, ignoring idle
    hold_batches, hold_seen = diff_returning_submarine_batches([s2, s3, s4, idle], base + 300, cold_seen, initialized=True)
    assert hold_batches == []
    assert hold_seen == cold_seen

    # Full chain from scratch: s1 (0m), s2 (5m), s3 (9m) batch together; s4 (2h) stays separate
    chain_hold, _ = diff_returning_submarine_batches([s3, s1, s4, s2], base + 300, [], initialized=True)
    assert chain_hold == []
    chain_emit, chain_seen = diff_returning_submarine_batches([s3, s1, s4, s2], base + 540, [], initialized=True)
    assert chain_emit == [[s1, s2, s3]]
    later_emit, _ = diff_returning_submarine_batches([s3, s1, s4, s2], base + 7200, chain_seen, initialized=True)
    assert later_emit == [[s4]]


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


def test_overview_embed_presets_funds_and_redacted():
    from fcfinance.models import BudgetFundSummary, OverviewSnapshot

    base = OverviewSnapshot(
        metadata="Last Transaction: 2026-12-01 · Total Records: 5 · Currency: Gil",
        total_assets="10,000,000",
        chest_balance="10,000,000",
        member_deposits="4,000,000",
        operating_income="7,000,000",
        operating_expense="1,000,000",
        net_operating="+6,000,000",
        housing_sub_net="5,000,000",
        reconciliation_summary="Reconciled",
        member_banking_enabled=False,
        budget_funds=(
            BudgetFundSummary(
                name="Medium Plot Fund",
                target_gil=20_000_000,
                current_gil=10_000_000,
                progress_percent=50.0,
            ),
        ),
    )
    spec = build_overview_embed(base, fc_name="Test FC")
    field_map = {f.name: f.value for f in spec.fields}
    assert "Member Donations" in field_map
    assert "Member Deposits" not in field_map
    assert "Goal: Medium Plot Fund" in field_map
    assert "50.0%" in field_map["Goal: Medium Plot Fund"]
    assert "10,000,000 / 20,000,000 Gil" in field_map["Goal: Medium Plot Fund"]

    redacted = OverviewSnapshot(
        metadata="Last Transaction: -",
        total_assets="0",
        chest_balance="0",
        member_deposits="0",
        operating_income="0",
        operating_expense="0",
        net_operating="0",
        housing_sub_net="0",
        reconciliation_summary="",
        privacy_mode="officers_only",
        redacted=True,
        budget_funds=(
            BudgetFundSummary(
                name="Housing Fund",
                target_gil=50_000_000,
                current_gil=0,
                progress_percent=42.5,
            ),
        ),
    )
    red_spec = build_overview_embed(redacted, fc_name="Private FC")
    red_map = {f.name: f.value for f in red_spec.fields}
    assert "Privacy" in red_map
    assert "Total Assets" not in red_map
    assert "42.5%" in red_map["Goal: Housing Fund"]
    assert "50,000,000" not in red_map["Goal: Housing Fund"]


def test_members_embed_respects_banking_and_share_flags():
    total = MemberSummary("TOTAL", "5,000,000", "100.0%", "3", "2026-12-01", withdrawn="1,000,000")
    members = [MemberSummary("Member A", "5,000,000", "100.0%", "3", "2026-12-01", withdrawn="1,000,000")]

    spec = build_members_embed(total, members, banking_enabled=False, shares_enabled=False)
    field_map = {f.name: f.value for f in spec.fields}
    assert "Total Donations" in field_map["Summary Totals"]
    assert "Withdrawn" not in field_map["Summary Totals"]
    assert "Withdrawn" not in field_map["Member Contributions"]
    assert "100.0%" not in field_map["Member Contributions"]
    assert "donations" in spec.description.lower()
