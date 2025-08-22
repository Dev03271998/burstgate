"""Shared test helpers: a tiny hand-computable chain and independent readers."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from burstgate import layout
from burstgate.data import LINE_ITEMS
from burstgate.pipeline import RunConfig
from burstgate.synth import make_stores, make_template
from burstgate.weeks import IsoWeek

NOW = datetime(2026, 11, 23, 6, 0, 0, tzinfo=UTC)
W47 = IsoWeek(2026, 47)
W46 = IsoWeek(2026, 46)
W45_ROOT = "2026-W45"


def clock() -> datetime:
    return NOW


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return path


# Mini chain. Store k (1-based) has, for line item j in 0..7, actual = 100*k + j, budget =
# actual + 10, prior year = actual - 5. So a store's totals are actual 800k+28, budget 800k+108,
# prior 800k-12. S-005 closed on 2026-10-31.
MINI_STORES = [
    ("S-001", "R1", "2020-01-01", ""),
    ("S-002", "R1", "2020-01-01", ""),
    ("S-003", "R2", "2020-01-01", ""),
    ("S-004", "R2", "2020-01-01", ""),
    ("S-005", "R2", "2020-01-01", "2026-10-31"),
    ("S-006", "R1", "2020-01-01", ""),
]


def mini_actual(store_no: int, item_index: int) -> int:
    return 100 * store_no + item_index


def mini_totals(store_no: int) -> tuple[Decimal, Decimal, Decimal]:
    return Decimal(800 * store_no + 28), Decimal(800 * store_no + 108), Decimal(800 * store_no - 12)


MINI_ROSTER = [
    ["alice", "alice@x.test", "store_manager", "store", "S-001", "2025-01-01", ""],
    ["bob", "bob@x.test", "store_manager", "store", "S-002", "2025-01-01", "2026-11-17"],
    ["bob", "bob@x.test", "store_manager", "store", "S-003", "2026-11-18", ""],
    ["carol", "carol@x.test", "store_manager", "store", "S-002", "2026-11-18", ""],
    ["dan", "dan@x.test", "regional_manager", "region", "R2", "2025-01-01", ""],
    ["erin", "erin@x.test", "store_manager", "store", "S-006", "2025-01-01", ""],
    ["erin", "erin@x.test", "acting_regional_manager", "region", "R1", "2026-11-01", "2026-11-30"],
    ["fran", "fran@x.test", "executive", "all", "", "2025-01-01", ""],
    ["gina", "gina@x.test", "store_manager", "store", "S-005", "2025-01-01", "2026-10-31"],
]


def write_mini(directory: Path, weeks: tuple[int, ...] = (46, 47)) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    facts = []
    for code, _region, _open, closed in MINI_STORES:
        number = int(code[2:])
        if closed:
            continue
        for week in weeks:
            for j, item in enumerate(LINE_ITEMS):
                actual = mini_actual(number, j)
                facts.append(
                    [
                        code,
                        f"2026-W{week:02d}",
                        item,
                        f"{actual}.00",
                        f"{actual + 10}.00",
                        f"{actual - 5}.00",
                    ]
                )
    paths = {
        "stores": write_csv(
            directory / "stores.csv",
            ["store_code", "region", "open_date", "close_date"],
            [list(s) for s in MINI_STORES],
        ),
        "facts": write_csv(
            directory / "pnl.csv",
            ["store_code", "iso_week", "line_item", "actual", "budget", "prior_year"],
            facts,
        ),
        "roster": write_csv(
            directory / "roster.csv",
            ["person", "email", "role", "scope_type", "scope_value", "valid_from", "valid_to"],
            MINI_ROSTER,
        ),
        "template": directory / "template.xlsx",
        "template_dirty": directory / "template_dirty.xlsx",
    }
    make_template(False).save(paths["template"])
    all_stores = [s for s in make_stores() if s.code <= "S-006"]
    make_template(True, all_stores).save(paths["template_dirty"])
    return paths


def mini_config(paths: dict[str, Path], workdir: Path, week: IsoWeek = W47, **kw) -> RunConfig:
    return RunConfig(
        week=week,
        roster=paths["roster"],
        facts=paths["facts"],
        stores=paths["stores"],
        template=paths["template"],
        workdir=workdir,
        **kw,
    )


def read_data_rows(path: Path) -> list[tuple]:
    ws = load_workbook(path)[layout.DATA_SHEET]
    return [
        tuple(c.value for c in row)
        for row in ws.iter_rows(min_row=layout.DATA_FIRST_ROW, max_col=7)
        if row[0].value is not None
    ]


def read_csv_facts(path: Path, week: str) -> dict[str, list[tuple[Decimal, Decimal, Decimal]]]:
    """Independent reader of the fact CSV (no burstgate code) grouped by store."""
    out: dict[str, list[tuple[Decimal, Decimal, Decimal]]] = {}
    with path.open(newline="") as handle:
        for row in csv.DictReader(handle):
            if row["iso_week"] == week:
                out.setdefault(row["store_code"], []).append(
                    (Decimal(row["actual"]), Decimal(row["budget"]), Decimal(row["prior_year"]))
                )
    return out
