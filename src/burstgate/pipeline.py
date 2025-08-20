"""The two-phase run: render and verify every pack, and only then release them for sending."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from .data import (
    DataError,
    FactRow,
    Store,
    check_week_complete,
    facts_for_week,
    load_facts,
    load_stores,
)
from .entitle import Resolution, load_roster, resolve
from .gate import GateFailure, GateItem, GateReport, SourceTotals, verify_all
from .ledger import Ledger
from .render import render_email, render_pack, sha256_hex
from .transport import Transport
from .weeks import IsoWeek

XLSX_TYPE = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
DEFAULT_SENDER = "finance-reports@example.com"

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class RunConfig:
    week: IsoWeek
    roster: Path
    facts: Path
    stores: Path
    template: Path
    workdir: Path
    run_id: str | None = None
    sender: str = DEFAULT_SENDER


@dataclass(frozen=True)
class Inputs:
    stores: dict[str, Store]
    facts: list[FactRow]
    by_store: dict[str, list[FactRow]]
    resolution: Resolution


@dataclass(frozen=True)
class Pack:
    email: str
    people: tuple[str, ...]
    stores: tuple[str, ...]
    path: Path
    sha256: str
    message_id: str
    subject: str
    html: str
    text: str


@dataclass
class RunResult:
    run_id: str
    packs: int
    sent: int = 0
    skipped: int = 0
    reconciled: int = 0
    drifted: list[str] = field(default_factory=list)


def load_inputs(cfg: RunConfig) -> Inputs:
    """Load and validate every input. Nothing is rendered when this raises."""
    stores = load_stores(cfg.stores)
    facts = load_facts(cfg.facts, stores)
    by_store = facts_for_week(facts, cfg.week)
    check_week_complete(by_store, stores, cfg.week)
    rows = load_roster(cfg.roster, stores)
    return Inputs(stores, facts, by_store, resolve(rows, stores, cfg.week))


def derive_run_id(cfg: RunConfig) -> str:
    """Same week and same inputs give the same run id, so a rerun resumes instead of restarting."""
    if cfg.run_id:
        return cfg.run_id
    digest = hashlib.sha256()
    for path in (cfg.roster, cfg.facts, cfg.stores, cfg.template):
        digest.update(path.read_bytes())
    return f"{cfg.week.label}-{digest.hexdigest()[:8]}"


def message_id_for(run_id: str, email: str) -> str:
    digest = hashlib.sha256(f"{run_id}\0{email}".encode()).hexdigest()[:32]
    return f"<{digest}@burstgate.invalid>"


def _slug(email: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", email.lower()).strip("_")


def build_packs(cfg: RunConfig, inputs: Inputs, run_id: str) -> list[Pack]:
    """Render every recipient's workbook to disk, sorted by email."""
    pack_dir = cfg.workdir / run_id / "packs"
    pack_dir.mkdir(parents=True, exist_ok=True)
    packs: list[Pack] = []
    used: set[str] = set()
    for recipient in inputs.resolution.recipients:
        name = f"{cfg.week.label}-{_slug(recipient.email)}.xlsx"
        if name in used:
            raise DataError([f"two recipients map to the same file name {name}"])
        used.add(name)
        raw = render_pack(cfg.template, recipient, cfg.week, inputs.stores, inputs.by_store)
        path = pack_dir / name
        path.write_bytes(raw)
        html, text = render_email(recipient, cfg.week, inputs.by_store)
        packs.append(
            Pack(
                email=recipient.email,
                people=recipient.people,
                stores=recipient.stores,
                path=path,
                sha256=sha256_hex(raw),
                message_id=message_id_for(run_id, recipient.email),
                subject=f"Store P&L pack {cfg.week.label}",
                html=html,
                text=text,
            )
        )
    return packs


def gate_packs(inputs: Inputs, packs: list[Pack], week: IsoWeek) -> GateReport:
    master = frozenset(inputs.stores)
    source = SourceTotals.build(inputs.by_store, week)
    items = [GateItem(p.email, p.path, frozenset(p.stores), p.html, p.text) for p in packs]
    return verify_all(items, master, source)


def prepare(cfg: RunConfig) -> tuple[str, Inputs, list[Pack], GateReport]:
    inputs = load_inputs(cfg)
    run_id = derive_run_id(cfg)
    packs = build_packs(cfg, inputs, run_id)
    return run_id, inputs, packs, gate_packs(inputs, packs, cfg.week)


def build_message(
    pack: Pack, cfg: RunConfig, run_id: str, raw: bytes, clock: Clock
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = cfg.sender
    msg["To"] = pack.email
    msg["Subject"] = pack.subject
    msg["Date"] = format_datetime(clock())
    msg["Message-ID"] = pack.message_id
    msg["X-Burstgate-Run"] = run_id
    msg["X-Burstgate-Attachment-SHA256"] = sha256_hex(raw)
    msg.set_content(pack.text)
    msg.add_alternative(pack.html, subtype="html")
    msg.add_attachment(raw, maintype=XLSX_TYPE[0], subtype=XLSX_TYPE[1], filename=pack.path.name)
    return msg


def execute(
    cfg: RunConfig, transport: Transport, ledger: Ledger, clock: Clock = utc_now
) -> RunResult:
    """Render and verify everything, then send. Raises ``GateFailure`` before any send."""
    run_id, _inputs, packs, report = prepare(cfg)
    for pack in packs:
        ledger.record_rendered(run_id, pack.email, pack.sha256, pack.message_id, str(pack.path))
    if not report.ok:
        raise GateFailure(report)
    ledger.mark_verified(run_id, [(p.email, p.sha256) for p in packs])

    result = RunResult(run_id=run_id, packs=len(packs))
    already = ledger.sent(run_id)
    on_transport = transport.sent_message_ids()
    for pack in packs:
        prior = already.get(pack.email)
        if prior is not None:
            result.skipped += 1
            if prior.sha256 != pack.sha256:
                result.drifted.append(pack.email)
            continue
        raw = pack.path.read_bytes()
        if sha256_hex(raw) != pack.sha256:
            raise RuntimeError(f"{pack.path.name} changed after verification")
        stamp = clock().isoformat()
        if pack.message_id in on_transport:
            ledger.mark_sent(run_id, pack.email, pack.sha256, stamp, reconciled=True)
            result.reconciled += 1
            continue
        transport.send(build_message(pack, cfg, run_id, raw, clock))
        ledger.mark_sent(run_id, pack.email, pack.sha256, stamp)
        result.sent += 1
    return result
