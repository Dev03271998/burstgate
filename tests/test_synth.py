from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal

from burstgate.data import LINE_ITEMS
from burstgate.synth import make_facts, make_roster, make_stores, make_template


def test_chain_shape():
    stores = make_stores()
    assert len(stores) == 120
    assert stores[0].code == "S-001" and stores[-1].code == "S-120"
    assert Counter(s.region for s in stores).keys() == {f"R{i}" for i in range(1, 10)}
    assert Counter(s.region for s in stores)["R3"] == 14
    assert [s.code for s in stores if s.closed] == ["S-099"]
    assert stores[98].closed == date(2026, 10, 31)


def test_facts_are_deterministic_and_complete():
    stores = make_stores()[:3]
    first, second = make_facts(stores), make_facts(stores)
    assert first == second
    assert len(first) == 3 * 52 * 8
    assert {f.line_item for f in first} == set(LINE_ITEMS)


def test_costs_negative_revenue_positive_and_two_decimals():
    facts = make_facts(make_stores()[:2], weeks=range(1, 3))
    for fact in facts:
        if fact.line_item == "revenue":
            assert fact.actual > 0
        else:
            assert fact.actual < 0
        assert fact.actual == fact.actual.quantize(Decimal("0.01"))


def test_closed_store_reports_until_week_44_only():
    stores = [s for s in make_stores() if s.code == "S-099"]
    weeks = sorted({f.week for f in make_facts(stores)})
    assert weeks[0] == "2026-W01" and weeks[-1] == "2026-W44"
    assert len(weeks) == 44


def test_roster_has_one_manager_per_store_and_planted_rows():
    rows = make_roster()
    managers = [r for r in rows if r.role == "store_manager"]
    assert len(managers) == 122  # 120 stores, the mover's new row, the new S-044 manager
    assert sum(r.role == "regional_manager" for r in rows) == 10  # 9 regions, R3 split by leave
    assert sum(r.role == "executive" for r in rows) == 4
    assert [r.person for r in rows if r.role == "acting_regional_manager"] == ["M-012"]


def test_template_variants():
    clean, dirty = make_template(False), make_template(True)
    assert clean.sheetnames == ["Summary", "Data"]
    assert dirty.sheetnames == ["Summary", "Data", "lookup"]
    assert dirty["lookup"].sheet_state == "hidden"
    assert dirty["lookup"].max_row == 120
