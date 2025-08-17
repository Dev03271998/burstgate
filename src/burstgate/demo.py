"""``burstgate demo``: the planted scenarios end to end on the seeded chain."""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from .data import DataError
from .entitle import ROLE_RANK
from .gate import GateFailure
from .ledger import Ledger
from .pipeline import RunConfig, execute, load_inputs
from .synth import write_dataset
from .transport import CrashError, FakeTransport
from .weeks import IsoWeek

DEMO_WEEK = IsoWeek(2026, 47)
CRASH_AFTER = 57
FIXED_NOW = datetime(2026, 11, 23, 6, 0, 0, tzinfo=UTC)


def run_demo(workdir: Path, out: Callable[[str], None] = print) -> int:
    """Run the scenarios, writing narration through ``out``. Returns 0 when every one behaves."""
    if workdir.exists():
        shutil.rmtree(workdir)
    data = write_dataset(workdir / "data")
    ledger_path = workdir / "ledger.sqlite"
    base = RunConfig(
        week=DEMO_WEEK,
        roster=data.roster,
        facts=data.facts,
        stores=data.stores,
        template=data.template,
        workdir=workdir / "work",
    )

    out(f"== Recipients for {DEMO_WEEK} ({DEMO_WEEK.start} to {DEMO_WEEK.end}) ==")
    inputs = load_inputs(base)
    by_role = Counter(r.primary_role for r in inputs.resolution.recipients)
    for role in sorted(by_role, key=ROLE_RANK.__getitem__):
        stores = sum(len(r.stores) for r in inputs.resolution.recipients if r.primary_role == role)
        out(f"  {role:<18} {by_role[role]:>4} packs   {stores:>5} store rows")
    out(f"  {'total':<18} {len(inputs.resolution.recipients):>4} packs")
    for empty in inputs.resolution.empty:
        out(f"  no pack for {empty.email} ({', '.join(empty.people)}): {empty.reason}")

    out("")
    out("== Run 0: fact file with a duplicated row ==")
    try:
        load_inputs(replace(base, facts=data.facts_duplicate))
    except DataError as exc:
        for line in exc.errors:
            out(f"  validation failed: {line}")
        out("  nothing rendered")

    out("")
    out("== Run 1: dirty template (hidden sheet 'lookup') ==")
    dirty_transport = FakeTransport()
    with Ledger(ledger_path) as ledger:
        try:
            execute(
                replace(base, template=data.template_dirty, run_id="demo-dirty"),
                dirty_transport,
                ledger,
                lambda: FIXED_NOW,
            )
        except GateFailure as failure:
            for line in failure.report.render().splitlines():
                out(f"  {line}")
        out(f"  {len(dirty_transport.messages)} sent")

    out("")
    out(f"== Run 2: clean template, transport dies after {CRASH_AFTER} sends ==")
    transport = FakeTransport(crash_after=CRASH_AFTER)
    clean = replace(base, run_id="demo-clean")
    with Ledger(ledger_path) as ledger:
        try:
            execute(clean, transport, ledger, lambda: FIXED_NOW)
        except CrashError as crash:
            out(f"  crash: {crash}")
        counts = ledger.counts("demo-clean")
        out(f"  ledger after crash: {_fmt(counts)}")

        out("")
        out("== Run 3: resume the same run ==")
        transport.disarm()
        result = execute(clean, transport, ledger, lambda: FIXED_NOW)
        out(f"  skipped {result.skipped} already sent, sent {result.sent} remaining")
        out(f"  ledger after resume: {_fmt(ledger.counts('demo-clean'))}")

        again = execute(clean, transport, ledger, lambda: FIXED_NOW)
        out(f"  rerun of the completed run: sent {again.sent}, skipped {again.skipped}")

        ids = {m["Message-ID"] for m in transport.messages}
        to = Counter(m["To"] for m in transport.messages)
        out("")
        out("== Delivery ==")
        out(
            f"  {len(transport.messages)} messages, {len(ids)} distinct Message-IDs, "
            f"max {max(to.values())} per recipient"
        )
        ok = (
            len(transport.messages) == len(ids) == len(inputs.resolution.recipients)
            and max(to.values()) == 1
        )
    return 0 if ok else 1


def _fmt(counts: dict[str, int]) -> str:
    return ", ".join(f"{state} {n}" for state, n in counts.items())
