"""P&L facts and the store master, loaded as Decimal with full validation.

Validation collects every problem it can find and raises a single :class:`DataError`, so an
analyst fixes a file once instead of once per rerun.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .weeks import IsoWeek, is_valid_week_label

# Revenue is positive, every cost line is negative, so a store's total is its operating result.
LINE_ITEMS: tuple[str, ...] = (
    "revenue",
    "cogs",
    "labour",
    "occupancy",
    "shrink",
    "marketing",
    "utilities",
    "other_opex",
)
LINE_ITEM_ORDER = {name: index for index, name in enumerate(LINE_ITEMS)}

CENT = Decimal("0.01")


class DataError(Exception):
    """One or more problems in an input file."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


@dataclass(frozen=True)
class Store:
    code: str
    region: str
    opened: date
    closed: date | None

    def open_during(self, week: IsoWeek) -> bool:
        """Open for at least one day of the week."""
        if self.opened > week.end:
            return False
        return self.closed is None or self.closed >= week.start


@dataclass(frozen=True)
class FactRow:
    store: str
    week: str
    line_item: str
    actual: Decimal
    budget: Decimal
    prior_year: Decimal

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.store, self.week, self.line_item)


FACT_COLUMNS = ("store_code", "iso_week", "line_item", "actual", "budget", "prior_year")
STORE_COLUMNS = ("store_code", "region", "open_date", "close_date")


def _read_rows(path: Path, columns: tuple[str, ...]) -> list[tuple[int, dict[str, str]]]:
    try:
        handle = path.open(newline="", encoding="utf-8")
    except OSError as exc:
        raise DataError([f"cannot read {path.name}: {exc.strerror}"]) from exc
    with handle:
        reader = csv.DictReader(handle)
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise DataError([f"{path.name}: missing column(s) {', '.join(missing)}"])
        return [(reader.line_num, row) for row in reader]


def parse_money(text: str) -> Decimal:
    """Parse a currency amount with at most two decimals; reject NaN, Inf and finer precision."""
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        raise ValueError(f"not a number: {text!r}") from None
    if not value.is_finite():
        raise ValueError(f"not a finite number: {text!r}")
    if value != value.quantize(CENT):
        raise ValueError(f"more than two decimals: {text!r}")
    return value.quantize(CENT)


def _parse_date(text: str, what: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"{what} is not an ISO date: {text!r}") from None


def load_stores(path: Path) -> dict[str, Store]:
    errors: list[str] = []
    stores: dict[str, Store] = {}
    for line, row in _read_rows(path, STORE_COLUMNS):
        code = (row["store_code"] or "").strip()
        try:
            if not code:
                raise ValueError("empty store_code")
            if code in stores:
                raise ValueError(f"duplicate store {code}")
            opened = _parse_date(row["open_date"], "open_date")
            closed = _parse_date(row["close_date"], "close_date") if row["close_date"] else None
            if closed is not None and closed < opened:
                raise ValueError(f"store {code} closes before it opens")
            region = row["region"].strip()
            if not region:
                raise ValueError(f"store {code} has no region")
        except ValueError as exc:
            errors.append(f"{path.name} line {line}: {exc}")
            continue
        stores[code] = Store(code, region, opened, closed)
    if errors:
        raise DataError(errors)
    return stores


def load_facts(path: Path, stores: dict[str, Store]) -> list[FactRow]:
    """Load the fact file. Duplicate (store, week, line item) keys and unknown stores fail."""
    errors: list[str] = []
    seen: dict[tuple[str, str, str], int] = {}
    facts: list[FactRow] = []
    for line, row in _read_rows(path, FACT_COLUMNS):
        store = (row["store_code"] or "").strip()
        week = (row["iso_week"] or "").strip()
        item = (row["line_item"] or "").strip()
        where = f"{path.name} line {line}"
        try:
            if store not in stores:
                raise ValueError(f"unknown store {store!r}")
            if not is_valid_week_label(week):
                raise ValueError(f"invalid ISO week {week!r} for store {store}")
            if item not in LINE_ITEM_ORDER:
                raise ValueError(f"unknown line item {item!r} for store {store} week {week}")
            key = (store, week, item)
            if key in seen:
                raise ValueError(
                    f"duplicate fact row for store {store} week {week} line item {item} "
                    f"(first seen on line {seen[key]})"
                )
            seen[key] = line
            actual = parse_money(row["actual"])
            budget = parse_money(row["budget"])
            prior = parse_money(row["prior_year"])
        except ValueError as exc:
            errors.append(f"{where}: {exc}")
            continue
        facts.append(FactRow(store, week, item, actual, budget, prior))
    if errors:
        raise DataError(errors)
    return facts


def facts_for_week(facts: Iterable[FactRow], week: IsoWeek) -> dict[str, list[FactRow]]:
    """Group one week's facts by store, line items in their fixed reporting order."""
    grouped: dict[str, list[FactRow]] = defaultdict(list)
    for fact in facts:
        if fact.week == week.label:
            grouped[fact.store].append(fact)
    for rows in grouped.values():
        rows.sort(key=lambda f: LINE_ITEM_ORDER[f.line_item])
    return dict(grouped)


def check_week_complete(
    by_store: dict[str, list[FactRow]], stores: dict[str, Store], week: IsoWeek
) -> None:
    """Every store open in the week must carry all line items; closed stores must carry none."""
    errors: list[str] = []
    for code in sorted(stores):
        rows = by_store.get(code, [])
        if stores[code].open_during(week):
            missing = [item for item in LINE_ITEMS if item not in {r.line_item for r in rows}]
            if missing:
                errors.append(
                    f"store {code} week {week} is missing line item(s): {', '.join(missing)}"
                )
        elif rows:
            errors.append(f"store {code} is closed in week {week} but has fact rows")
    if errors:
        raise DataError(errors)


def totals(rows: Iterable[FactRow]) -> tuple[Decimal, Decimal, Decimal]:
    actual = budget = prior = Decimal("0.00")
    for row in rows:
        actual += row.actual
        budget += row.budget
        prior += row.prior_year
    return actual, budget, prior
