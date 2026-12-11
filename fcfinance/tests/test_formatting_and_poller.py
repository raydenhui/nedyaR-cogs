from fcfinance.formatting import (
    COLOR_AMBER,
    COLOR_BLUE,
    COLOR_GREEN,
    COLOR_RED,
    build_audit_embed,
    build_new_transaction_embed,
    build_overview_embed,
)
from fcfinance.models import AuditResult, LedgerEntry, OverviewSnapshot
from fcfinance.poller import diff_new_entries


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
