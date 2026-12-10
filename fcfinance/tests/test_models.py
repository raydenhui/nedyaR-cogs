import pytest

from fcfinance.models import (
    TransactionInput,
    build_form_record_row,
    extract_spreadsheet_id,
    format_gil,
    ledger_entry_key,
    normalize_category,
    normalize_date_iso,
    parse_gil,
    parse_ledger,
    parse_loan_tail,
    parse_members,
    parse_overview,
    parse_submarines,
)


def test_extract_spreadsheet_id_from_url_and_raw():
    sid = "14WAb2dT7nXXVAeACC-okqUYPxAVRsWss0eU5a5tEOn8"
    url = f"https://docs.google.com/spreadsheets/d/{sid}/edit#gid=1427300118"
    assert extract_spreadsheet_id(url) == sid
    assert extract_spreadsheet_id(f"  {sid}  ") == sid


@pytest.mark.parametrize("bad", ["", "short", "https://example.com/not-a-sheet"])
def test_extract_spreadsheet_id_rejects_invalid(bad):
    with pytest.raises(ValueError):
        extract_spreadsheet_id(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24,814,682", 24_814_682),
        ("+450,000", 450_000),
        ("-19,600,569", -19_600_569),
        ("1.5m", 1_500_000),
        ("450k", 450_000),
        ("2b", 2_000_000_000),
        ("1,250 Gil", 1_250),
        (500000, 500_000),
    ],
)
def test_parse_gil_valid(raw, expected):
    assert parse_gil(raw) == expected


@pytest.mark.parametrize("bad", ["", "abc", "12.5", "k", True])
def test_parse_gil_invalid(bad):
    with pytest.raises(ValueError):
        parse_gil(bad)


def test_format_gil():
    assert format_gil(24_814_682) == "24,814,682"
    assert format_gil(-5000, signed=True) == "-5,000"
    assert format_gil(5000, signed=True) == "+5,000"


def test_normalize_category_aliases():
    assert normalize_category("sub", "income") == "Submarine / Workshop"
    assert normalize_category("mb", "income") == "Market Board / Crafting"
    assert normalize_category("housing", "expense") == "Housing"
    assert normalize_category("mrm", "expense") == "Consumables Buying"
    assert normalize_category("fund", "expense") == "Member Continuing Fund"
    with pytest.raises(ValueError):
        normalize_category("housing", "income")


def test_parse_loan_tail():
    assert parse_loan_tail("30 Gear meld") == (30, "Gear meld")
    assert parse_loan_tail("Gear meld") == (0, "Gear meld")
    assert parse_loan_tail("") == (0, "")
    assert parse_loan_tail("14") == (14, "")


def test_build_form_record_row_all_types_leave_legacy_cols_empty():
    dep = build_form_record_row(
        TransactionInput(
            kind="deposit",
            member="nedyaR Sol",
            amount=1_000_000,
            date_str="2026-12-01",
            details="Monthly dues",
        ),
        timestamp_str="2026-12-01 10:00:00",
    )
    assert len(dep) == 27
    assert dep[0] == "2026-12-01 10:00:00"
    assert dep[1] == "Deposit"
    assert dep[2:6] == ["nedyaR Sol", "2026-12-01", 1_000_000, "Monthly dues"]
    assert dep[15:19] == ["", "", "", ""]

    loan = build_form_record_row(
        TransactionInput(
            kind="loan",
            member="Ando Ryuuu",
            amount=2_000_000,
            date_str="2026-12-02",
            no_interest_days=14,
            details="Pentamelds",
        ),
        timestamp_str="2026-12-02 12:00:00",
    )
    assert loan[1] == "Loan or pay off"
    assert loan[6:12] == ["Ando Ryuuu", "Loan", "2026-12-02", 14, 2_000_000, "Pentamelds"]
    assert loan[15:19] == ["", "", "", ""]

    repay = build_form_record_row(
        TransactionInput(
            kind="repay",
            member="Ando Ryuuu",
            amount=2_000_000,
            date_str="2026-12-10",
            details="Paid back",
        ),
        timestamp_str="2026-12-10 12:00:00",
    )
    assert repay[1] == "Loan or pay off"
    assert repay[6:8] == ["Ando Ryuuu", "Repayment"]
    assert repay[12:15] == ["2026-12-10", 2_000_000, "Paid back"]
    assert repay[15:19] == ["", "", "", ""]

    inc = build_form_record_row(
        TransactionInput(
            kind="income",
            category="sub",
            amount=450_000,
            date_str="2026-12-03",
            details="OJ salvage",
        ),
        timestamp_str="2026-12-03 15:00:00",
    )
    assert inc[1] == "Company income"
    assert inc[19:23] == ["Submarine / Workshop", "2026-12-03", 450_000, "OJ salvage"]
    assert inc[15:19] == ["", "", "", ""]

    exp = build_form_record_row(
        TransactionInput(
            kind="expense",
            category="mrm",
            amount=1_650_000,
            date_str="2026-12-04",
            details="1000 MRM",
        ),
        timestamp_str="2026-12-04 18:00:00",
    )
    assert exp[1] == "Company Expenses"
    assert exp[23:27] == ["Consumables Buying", "2026-12-04", 1_650_000, "1000 MRM"]
    assert exp[15:19] == ["", "", "", ""]


def test_normalize_date_iso_rejects_bad_format():
    with pytest.raises(ValueError):
        normalize_date_iso("12/01/2026")


def test_parse_overview_members_submarines_and_ledger():
    kpis = [
        ["Last Transaction: 2026-11-29 · Total Records: 69"],
        [],
        ["TOTAL ASSETS", "", "NET CHEST", "", "MEMBER DEPOSITS", "", "LOANS"],
        ["24,814,682", "", "24,814,682", "", "70,000,000", "", "0"],
        [],
        [],
        ["OP INCOME", "", "OP EXPENSE", "", "NET OP", "", "HOUSING & SUB"],
        ["6,175,595", "", "51,360,913", "", "-45,185,318", "", "41,584,545"],
    ]
    audit = [["2026-12-10", "nedyaR Sol", "24,814,682", "24,814,682", "0", "Matched ✓", "Clean"]]
    recon = [["Member Deposits", "70,000,000"], ["+ Net Operating", "-45,185,318"]]
    ov = parse_overview(kpis, audit, recon)
    assert ov.total_assets == "24,814,682"
    assert ov.net_operating == "-45,185,318"
    assert ov.audit_variance == "0"
    assert "Member Deposits: 70,000,000" in ov.reconciliation_summary

    total, members, loans = parse_members(
        [
            ["TOTAL 總計", "70,000,000", "100.0%", "32", "2024-10-01", "6,210,000", "6,210,000", "0", "All Clear"],
            ["Litah Larkspur", "30,000,000", "42.9%", "6", "2024-07-10", "0", "0", "0", "Clear"],
        ],
        [["✓ No active loans — all members clear"]],
    )
    assert total is not None and total.total_deposit == "70,000,000"
    assert len(members) == 1
    assert loans == []

    fleet = parse_submarines(
        [
            ["21,909,129", "", "2,308,560", "", "-19,600,569", "", "10.5%"],
            ["7 expenses", "", "1 income", "", "19.6M left", "", "Est. 44 days"],
        ],
        [
            ["Sub 1", "Nebula", "120", "W+S+C+C+", "JORZ", "Voyaging", "450,000", ""],
            ["FLEET TOTAL", "1 / 4 named", "120.0", "", "", "", "450,000", ""],
        ],
        [["480", "20", "999", "50,000", "2026-12-10", "nedyaR", "OK"]],
    )
    assert fleet.roi == "10.5%"
    assert fleet.slots[0].build == "W+S+C+C+"
    assert fleet.stock.mrm_stock == "480"

    entries = parse_ledger(
        [
            [
                "2026-06-09",
                "Income",
                "Submarine / Workshop",
                "Operating",
                "",
                "2,308,560",
                "+2,308,560",
                "+2,308,560",
                "33,814,682",
                "Sold extra shark components",
                "2026-06-09 21:58",
            ]
        ]
    )
    assert len(entries) == 1
    assert "2026-06-09 21:58|2026-06-09|Income|" in ledger_entry_key(entries[0])
