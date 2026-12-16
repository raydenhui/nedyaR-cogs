import pytest

from fcfinance.models import (
    LedgerEntry,
    format_gil,
    format_return_countdown,
    ledger_entry_key,
    normalize_category,
    normalize_date_iso,
    parse_duration_minutes,
    parse_gil,
    parse_loan_tail,
    parse_submit_tail,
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


def test_parse_submit_tail():
    assert parse_submit_tail("income", "sub OJ salvage") == ("Submarine / Workshop", 0, "OJ salvage")
    assert parse_submit_tail("expense", "mrm Bought 100 tanks") == ("Consumables Buying", 0, "Bought 100 tanks")
    assert parse_submit_tail("expense", "Market repair fund") == ("Others", 0, "Market repair fund")
    assert parse_submit_tail("expense", "") == ("Others", 0, "")
    assert parse_submit_tail("loan", "21 Relic craft") == ("", 21, "Relic craft")
    assert parse_submit_tail("deposit", "Monthly dues") == ("", 0, "Monthly dues")
    assert parse_submit_tail("withdraw", "Craft mats") == ("", 0, "Craft mats")
    assert parse_submit_tail("withdrawal", "Return extra") == ("", 0, "Return extra")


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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 0),
        ("idle", 0),
        ("18h", 1080),
        ("24", 1440),
        ("1.5h", 90),
        ("24h30m", 1470),
        ("1d12h", 2160),
        ("90m", 90),
    ],
)
def test_parse_duration_minutes_valid(raw, expected):
    assert parse_duration_minutes(raw) == expected


@pytest.mark.parametrize("bad", ["", "abc", "-5h", "31d", "18x"])
def test_parse_duration_minutes_invalid(bad):
    with pytest.raises(ValueError):
        parse_duration_minutes(bad)


def test_format_return_countdown_rollover():
    now = 1_700_000_000
    assert format_return_countdown(0, now) == "Idle"
    assert format_return_countdown(now - 5, now) == "Ready!"
    assert format_return_countdown(now + 3599, now) == "1h 00m"
    assert format_return_countdown(now + 7190, now) == "2h 00m"
    assert format_return_countdown(now + 90_000, now) == "1d 01h"
