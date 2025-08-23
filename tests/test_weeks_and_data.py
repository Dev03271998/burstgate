from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from helpers import W47, write_csv, write_mini

from burstgate.data import (
    DataError,
    check_week_complete,
    facts_for_week,
    load_facts,
    load_stores,
    parse_money,
    totals,
)
from burstgate.weeks import IsoWeek


def test_iso_week_bounds():
    week = IsoWeek.parse("2026-W47")
    assert (week.start, week.end) == (date(2026, 11, 16), date(2026, 11, 22))
    assert week.label == "2026-W47"
    assert date(2026, 11, 18).isoweekday() == 3  # the planted Wednesday


@pytest.mark.parametrize("text", ["2026-47", "2026-W54", "26-W01", "2026-W00", "W47"])
def test_iso_week_rejects_bad_labels(text):
    with pytest.raises(ValueError):
        IsoWeek.parse(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("12.50", Decimal("12.50")), ("-3", Decimal("-3.00")), ("0.1", Decimal("0.10"))],
)
def test_parse_money_quantises_to_cents(text, expected):
    assert parse_money(text) == expected
    assert str(parse_money(text)) == str(expected)


@pytest.mark.parametrize("text", ["1.234", "abc", "NaN", "Infinity", ""])
def test_parse_money_rejects(text):
    with pytest.raises(ValueError):
        parse_money(text)


def test_store_open_during_boundaries(mini):
    stores = load_stores(mini["stores"])
    closed = stores["S-005"]
    assert closed.closed == date(2026, 10, 31)
    assert not closed.open_during(IsoWeek(2026, 45))
    assert closed.open_during(IsoWeek(2026, 44))  # closed on the Saturday of W44
    assert stores["S-001"].open_during(W47)


def test_duplicate_fact_row_names_store_week_and_line_item(tmp_path, mini):
    stores = load_stores(mini["stores"])
    rows = mini["facts"].read_text().splitlines()
    dup = tmp_path / "dup.csv"
    dup.write_text("\n".join([*rows, rows[5]]) + "\n")
    with pytest.raises(DataError) as info:
        load_facts(dup, stores)
    message = str(info.value)
    key = rows[5].split(",")
    assert f"store {key[0]} week {key[1]} line item {key[2]}" in message
    assert "duplicate" in message


def test_unknown_store_and_bad_values_are_all_reported(tmp_path, mini):
    stores = load_stores(mini["stores"])
    bad = write_csv(
        tmp_path / "bad.csv",
        ["store_code", "iso_week", "line_item", "actual", "budget", "prior_year"],
        [
            ["S-999", "2026-W47", "revenue", "1.00", "1.00", "1.00"],
            ["S-001", "2026-W47", "bogus", "1.00", "1.00", "1.00"],
            ["S-001", "2026-W47", "revenue", "1.005", "1.00", "1.00"],
            ["S-001", "2026-47", "revenue", "1.00", "1.00", "1.00"],
        ],
    )
    with pytest.raises(DataError) as info:
        load_facts(bad, stores)
    assert len(info.value.errors) == 4
    assert "unknown store 'S-999'" in info.value.errors[0]


def test_missing_columns_fail_fast(tmp_path, mini):
    path = write_csv(tmp_path / "x.csv", ["store_code", "iso_week"], [])
    with pytest.raises(DataError, match="missing column"):
        load_facts(path, load_stores(mini["stores"]))


def test_week_must_be_complete_for_open_stores(mini):
    stores = load_stores(mini["stores"])
    by_store = facts_for_week(load_facts(mini["facts"], stores), W47)
    check_week_complete(by_store, stores, W47)  # passes
    del by_store["S-003"][3]
    with pytest.raises(DataError, match="store S-003 week 2026-W47 is missing line item"):
        check_week_complete(by_store, stores, W47)


def test_facts_for_week_orders_line_items_and_totals_are_exact(tmp_path):
    paths = write_mini(tmp_path / "m2")
    stores = load_stores(paths["stores"])
    by_store = facts_for_week(load_facts(paths["facts"], stores), W47)
    assert [r.line_item for r in by_store["S-002"]][:3] == ["revenue", "cogs", "labour"]
    assert totals(by_store["S-002"]) == (Decimal("1628.00"), Decimal("1708.00"), Decimal("1588.00"))
