import pytest

from fcfinance.models import (
    LedgerEntry,
    format_gil,
    ledger_entry_key,
    normalize_category,
    normalize_date_iso,
    parse_gil,
    parse_loan_tail,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12,500,000", 12_500_000),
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
    assert format_gil(12_500_000) == "12,500,000"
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


def test_normalize_date_iso_rejects_bad_format():
    with pytest.raises(ValueError):
        normalize_date_iso("12/01/2026")


def test_ledger_entry_key_is_stable_and_trimmed():
    entry = LedgerEntry(
        date="2026-06-09",
        tx_type="Income",
        category="Submarine / Workshop",
        scope="Operating",
        member=" Tataru Taru ",
        amount="2,308,560",
        chest_flow="+2,308,560",
        asset_impact="+2,308,560",
        chest_balance="15,000,000",
        details="Sold extra parts",
        submitted="2026-06-09 21:58",
    )
    assert (
        ledger_entry_key(entry)
        == "2026-06-09 21:58|2026-06-09|Income|Submarine / Workshop|Tataru Taru|2,308,560|Sold extra parts"
    )
