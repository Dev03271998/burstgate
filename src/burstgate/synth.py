"""Seeded generator for a fictional retail chain and its planted reporting hazards.

Everything is derived from integer arithmetic on a seeded ``random.Random`` (no floats, no clock),
so the data is identical on every machine. The chain has 120 stores S-001..S-120 in 9 regions
(store k is in region R((k-1) mod 9 + 1)), 52 weeks of 2026 P&L with 8 line items in cents, one
manager per store, 9 regional managers and 4 executives.

Planted for report week 2026-W47 (16-22 November 2026):

* S-099 closed on 2026-10-31. Its manager's scope ended that day; there are no facts after W44.
* M-031 moved from S-044 to S-071 effective Wednesday 18 November. S-071's previous manager
  (M-071) is scoped to 17 November, and S-044 gets a new manager (M-121) from 18 November.
* R3's regional manager is on leave until 30 November; S-012's manager (M-012) acts for R3 under
  the same email address.
* ``template_dirty.xlsx`` carries a hidden sheet ``lookup`` that lists every store code.
* ``pnl_duplicate.csv`` repeats one (store, week, line item) row.
"""

from __future__ import annotations

import csv
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font

from . import layout
from .data import FACT_COLUMNS, LINE_ITEMS, STORE_COLUMNS, FactRow, Store, parse_money
from .entitle import ROSTER_COLUMNS, RosterRow

SEED = 19
STORE_COUNT = 120
REGION_COUNT = 9
YEAR = 2026
WEEKS = 52
CLOSED_STORE = "S-099"
CLOSED_ON = date(2026, 10, 31)
MOVER = "M-031"
MOVE_FROM, MOVE_TO = "S-044", "S-071"
MOVE_DATE = date(2026, 11, 18)
ACTING_STORE, ACTING_REGION = "S-012", "R3"
LEAVE_REGION_BACK = date(2026, 11, 30)
DUPLICATE_ROW = ("S-005", f"{YEAR}-W47", "labour")
LONG_AGO = date(2025, 1, 1)

# Cost ratio to revenue in basis points, per line item. Costs are stored as negative amounts.
_COST_BP = {
    "cogs": 5600,
    "labour": 1700,
    "occupancy": 600,
    "shrink": 120,
    "marketing": 200,
    "utilities": 150,
    "other_opex": 200,
}


def store_code(index: int) -> str:
    return f"S-{index:03d}"


def make_stores() -> list[Store]:
    stores = []
    for i in range(1, STORE_COUNT + 1):
        code = store_code(i)
        region = f"R{(i - 1) % REGION_COUNT + 1}"
        opened = date(2015, 1, 1) + timedelta(days=(i * 53) % 2500)
        stores.append(Store(code, region, opened, CLOSED_ON if code == CLOSED_STORE else None))
    return stores


def cents_str(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole}.{frac:02d}"


def make_facts(stores: list[Store], weeks: range = range(1, WEEKS + 1)) -> list[FactRow]:
    """52 weeks of P&L per store. Closed stores stop reporting after their last open week."""
    facts: list[FactRow] = []
    for index, store in enumerate(stores, start=1):
        rng = random.Random(SEED * 1000 + index)
        base = rng.randint(6_000_000, 22_000_000)  # weekly revenue in cents
        fixed_bp = {item: bp + rng.randint(-150, 150) for item, bp in _COST_BP.items()}
        for week in weeks:
            monday = date.fromisocalendar(YEAR, week, 1)
            if store.closed is not None and store.closed < monday:
                continue
            season = 100 + ((week * 7) % 13 - 6) * 2
            revenue = base * (season + rng.randint(-6, 6)) // 100
            label = f"{YEAR}-W{week:02d}"
            facts.append(_fact(store.code, label, "revenue", revenue, rng, sign=1))
            for item in LINE_ITEMS[1:]:
                bp = fixed_bp[item] + rng.randint(-60, 60)
                facts.append(_fact(store.code, label, item, revenue * bp // 10_000, rng, sign=-1))
    return facts


def _fact(code: str, week: str, item: str, actual: int, rng: random.Random, sign: int) -> FactRow:
    budget = actual * (10_000 + rng.randint(-300, 500)) // 10_000
    prior = actual * (10_000 + rng.randint(-700, 300)) // 10_000
    return FactRow(
        code,
        week,
        item,
        parse_money(cents_str(sign * actual)),
        parse_money(cents_str(sign * budget)),
        parse_money(cents_str(sign * prior)),
    )


def _manager_ids() -> dict[str, str]:
    managers = {store_code(i): f"M-{i:03d}" for i in range(1, STORE_COUNT + 1)}
    # M-031 manages S-044 until the move; the person who would have had S-044 takes S-031.
    displaced = managers[MOVE_FROM]
    managers[store_code(31)] = displaced
    managers[MOVE_FROM] = MOVER
    return managers


def _email(person: str) -> str:
    return f"{person.lower().replace('-', '')}@stores.example.com"


def make_roster() -> list[RosterRow]:
    managers = _manager_ids()
    rows: list[RosterRow] = []
    ends = {
        CLOSED_STORE: CLOSED_ON,
        MOVE_FROM: MOVE_DATE - timedelta(days=1),
        MOVE_TO: MOVE_DATE - timedelta(days=1),
    }
    for i in range(1, STORE_COUNT + 1):
        code = store_code(i)
        person = managers[code]
        rows.append(
            RosterRow(
                person, _email(person), "store_manager", "store", code, LONG_AGO, ends.get(code)
            )
        )
    rows.append(RosterRow(MOVER, _email(MOVER), "store_manager", "store", MOVE_TO, MOVE_DATE, None))
    rows.append(
        RosterRow("M-121", _email("M-121"), "store_manager", "store", MOVE_FROM, MOVE_DATE, None)
    )
    for r in range(1, REGION_COUNT + 1):
        person, email = f"RM-{r}", f"rm{r}@regions.example.com"
        region = f"R{r}"
        if region == ACTING_REGION:
            rows.append(
                RosterRow(
                    person,
                    email,
                    "regional_manager",
                    "region",
                    region,
                    LONG_AGO,
                    date(2026, 10, 25),
                )
            )
            rows.append(
                RosterRow(
                    person, email, "regional_manager", "region", region, LEAVE_REGION_BACK, None
                )
            )
        else:
            rows.append(
                RosterRow(person, email, "regional_manager", "region", region, LONG_AGO, None)
            )
    acting = managers[ACTING_STORE]
    rows.append(
        RosterRow(
            acting,
            _email(acting),
            "acting_regional_manager",
            "region",
            ACTING_REGION,
            date(2026, 10, 26),
            date(2026, 11, 29),
        )
    )
    for n in range(1, 5):
        rows.append(
            RosterRow(f"EX-{n}", f"exec{n}@hq.example.com", "executive", "all", "", LONG_AGO, None)
        )
    return rows


def make_template(dirty: bool = False, stores: list[Store] | None = None) -> Workbook:
    """The analyst's template. The dirty variant was saved with a hidden lookup sheet."""
    wb = Workbook()
    summary = wb.active
    summary.title = layout.SUMMARY_SHEET
    summary["A1"] = "Weekly store P&L pack"
    summary["A1"].font = Font(bold=True, size=14)
    wb.create_sheet(layout.DATA_SHEET)
    if dirty:
        lookup = wb.create_sheet("lookup")
        for row, store in enumerate(stores or make_stores(), start=1):
            lookup.cell(row=row, column=1, value=store.code)
            lookup.cell(row=row, column=2, value=store.region)
        lookup.sheet_state = "hidden"
    return wb


@dataclass(frozen=True)
class Dataset:
    directory: Path
    stores: Path
    facts: Path
    facts_duplicate: Path
    roster: Path
    template: Path
    template_dirty: Path


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[tuple]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)


def write_dataset(directory: Path) -> Dataset:
    directory.mkdir(parents=True, exist_ok=True)
    stores = make_stores()
    facts = make_facts(stores)
    fact_rows = [(f.store, f.week, f.line_item, f.actual, f.budget, f.prior_year) for f in facts]
    paths = Dataset(
        directory,
        directory / "stores.csv",
        directory / "pnl.csv",
        directory / "pnl_duplicate.csv",
        directory / "roster.csv",
        directory / "template.xlsx",
        directory / "template_dirty.xlsx",
    )
    _write_csv(
        paths.stores,
        STORE_COLUMNS,
        [
            (s.code, s.region, s.opened.isoformat(), s.closed.isoformat() if s.closed else "")
            for s in stores
        ],
    )
    _write_csv(paths.facts, FACT_COLUMNS, fact_rows)
    repeated = next(r for r in fact_rows if (r[0], r[1], r[2]) == DUPLICATE_ROW)
    _write_csv(paths.facts_duplicate, FACT_COLUMNS, [*fact_rows, repeated])
    _write_csv(
        paths.roster,
        ROSTER_COLUMNS,
        [
            (
                r.person,
                r.email,
                r.role,
                r.scope_type,
                r.scope_value,
                r.valid_from.isoformat(),
                r.valid_to.isoformat() if r.valid_to else "",
            )
            for r in make_roster()
        ],
    )
    make_template(False).save(paths.template)
    make_template(True, stores).save(paths.template_dirty)
    return paths
