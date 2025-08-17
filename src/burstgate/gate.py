"""The release gate. It never trusts the code that filtered the data.

Every rendered pack is re-opened from disk. Every cell of every sheet (hidden and very hidden
included), every defined name, comment, header and footer, the document properties and finally
every raw part of the zip package are searched for store codes from the master. A store code
outside the recipient's entitlement is a ``LEAK``. Per-store totals, the Data rows and the
Summary SUM formulas are then tied to the source facts to the cent.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from . import layout
from .data import CENT, FactRow, totals
from .weeks import IsoWeek

_SUM_RE = re.compile(r"^=SUM\((?:([A-Za-z_]+)!)?([A-Z]+)(\d+):([A-Z]+)(\d+)\)$")
_DIFF_RE = re.compile(r"^=([A-Z]+)(\d+)-([A-Z]+)(\d+)$")
_HEADER_FOOTER_PARTS = ("left", "center", "right")


@dataclass(frozen=True)
class Finding:
    kind: str  # LEAK | TOTAL | ROW | STRUCTURE | UNREADABLE
    recipient: str
    where: str
    detail: str


@dataclass(frozen=True)
class SourceTotals:
    """Per-store totals and rows from the validated source facts for one week."""

    week: IsoWeek
    rows: Mapping[str, list[FactRow]]
    totals: Mapping[str, tuple[Decimal, Decimal, Decimal]]

    @classmethod
    def build(cls, by_store: Mapping[str, list[FactRow]], week: IsoWeek) -> SourceTotals:
        return cls(week, by_store, {code: totals(rows) for code, rows in by_store.items()})


@dataclass(frozen=True)
class GateItem:
    email: str
    path: Path
    allowed: frozenset[str]
    html: str
    text: str = ""


@dataclass(frozen=True)
class GateReport:
    checked: int
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        return not self.findings

    def render(self) -> str:
        """A stable, human-readable report: one line per kind and container."""
        if self.ok:
            return f"GATE PASSED: {self.checked} packs re-read, no findings"
        lines = [f"GATE FAILED: {len(self.findings)} finding(s) across {self.checked} packs"]
        groups: dict[tuple[str, str], list[Finding]] = defaultdict(list)
        for finding in self.findings:
            groups[(finding.kind, finding.where)].append(finding)
        for (kind, where), items in sorted(groups.items()):
            packs = sorted({f.recipient for f in items})
            sample = items[0].detail
            lines.append(f"{kind} {where}: {len(packs)} packs affected (e.g. {packs[0]}: {sample})")
        return "\n".join(lines)

    @property
    def leaks(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.kind == "LEAK")


class GateFailure(Exception):
    def __init__(self, report: GateReport):
        self.report = report
        super().__init__(report.render())


@lru_cache(maxsize=8)
def _patterns(master: frozenset[str]) -> tuple[re.Pattern[str], re.Pattern[bytes]] | None:
    """Patterns built from the master's own codes, whatever format the chain uses.

    Longest code first so a code that prefixes another cannot shadow it; a match must not touch
    a letter or digit on either side, so ``S-10`` is not found inside ``S-100``.
    """
    if not master:
        return None
    ordered = sorted(master, key=lambda code: (-len(code), code))
    body = "|".join(re.escape(code) for code in ordered)
    text = re.compile(rf"(?<![A-Za-z0-9])(?:{body})(?![A-Za-z0-9])")
    raw = re.compile(
        rb"(?<![A-Za-z0-9])(?:" + b"|".join(re.escape(c.encode()) for c in ordered) + rb")"
        rb"(?![A-Za-z0-9])"
    )
    return text, raw


def _codes_in(text: str, master: frozenset[str]) -> set[str]:
    patterns = _patterns(master)
    return set(patterns[0].findall(text)) if patterns else set()


def _header_footer_texts(ws: Worksheet) -> Iterable[tuple[str, str]]:
    for label, hf in (
        ("header", (ws.oddHeader, ws.evenHeader, ws.firstHeader)),
        ("footer", (ws.oddFooter, ws.evenFooter, ws.firstFooter)),
    ):
        for part in hf:
            for side in _HEADER_FOOTER_PARTS:
                text = getattr(part, side).text
                if text:
                    yield label, text


def _scan_workbook(workbook: Workbook, master: frozenset[str]) -> list[tuple[str, str, set[str]]]:
    """Return ``(where, detail, codes)`` for every container that mentions a master store code."""
    hits: list[tuple[str, str, set[str]]] = []

    def note(where: str, detail: str, text: str) -> None:
        codes = _codes_in(text, master)
        if codes:
            hits.append((where, detail, codes))

    props = workbook.properties
    for name in ("title", "subject", "creator", "description", "keywords", "category"):
        note("document properties", f"{name}", str(getattr(props, name, "") or ""))
    for custom in workbook.custom_doc_props.props:
        note("document properties", f"custom {custom.name}", f"{custom.name} {custom.value}")
    for name, defined in workbook.defined_names.items():
        note(f"defined name '{name}'", defined.attr_text or "", f"{name} {defined.attr_text}")

    for ws in workbook.worksheets:
        state = "" if ws.sheet_state == "visible" else f" ({ws.sheet_state})"
        sheet = f"sheet '{ws.title}'{state}"
        note(sheet, "sheet name", ws.title)
        for name, defined in ws.defined_names.items():
            note(f"defined name '{name}' on {sheet}", defined.attr_text or "", defined.attr_text)
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None:
                    note(sheet, f"cell {cell.coordinate}", str(cell.value))
                if cell.comment is not None:
                    note(f"comment on {sheet}", f"cell {cell.coordinate}", cell.comment.text)
                if cell.hyperlink is not None:
                    link = f"{cell.hyperlink.target or ''} {cell.hyperlink.location or ''}"
                    note(f"hyperlink on {sheet}", f"cell {cell.coordinate}", link)
        for label, text in _header_footer_texts(ws):
            note(f"{label} of {sheet}", label, text)
    return hits


def _scan_package(raw: bytes, master: frozenset[str]) -> list[tuple[str, set[str]]]:
    """Search every raw part of the zip, so nothing the workbook model hides can pass."""
    out: list[tuple[str, set[str]]] = []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for name in sorted(archive.namelist()):
            patterns = _patterns(master)
            if patterns is None:
                return out
            found = {m.decode() for m in patterns[1].findall(archive.read(name))}
            if found:
                out.append((name, found))
    return out


# -- totals ---------------------------------------------------------------------------------


def _number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return Decimal(str(value)).quantize(CENT)


class _Evaluator:
    """Evaluates the two formula shapes burstgate writes: SUM over a column range, and A-B."""

    def __init__(self, workbook: Workbook, default_sheet: str):
        self.workbook = workbook
        self.default_sheet = default_sheet

    def value(self, sheet: str, col: str, row: int, depth: int = 0) -> Decimal:
        if depth > 8:
            raise ValueError("formula nesting too deep")
        raw = self.workbook[sheet][f"{col}{row}"].value
        if isinstance(raw, str) and raw.startswith("="):
            return self.evaluate(raw, sheet, depth + 1)
        number = _number(raw)
        if number is None:
            if raw is None:
                return Decimal("0.00")
            raise ValueError(f"{sheet}!{col}{row} is not numeric: {raw!r}")
        return number

    def evaluate(self, formula: str, sheet: str, depth: int = 0) -> Decimal:
        match = _SUM_RE.match(formula)
        if match:
            target = match.group(1) or sheet
            c1, r1, c2, r2 = (
                match.group(2),
                int(match.group(3)),
                match.group(4),
                int(match.group(5)),
            )
            if c1 != c2 or target not in self.workbook.sheetnames:
                raise ValueError(f"unsupported formula {formula}")
            return sum(
                (self.value(target, c1, r, depth) for r in range(r1, r2 + 1)), Decimal("0.00")
            )
        match = _DIFF_RE.match(formula)
        if match:
            left = self.value(sheet, match.group(1), int(match.group(2)), depth)
            right = self.value(sheet, match.group(3), int(match.group(4)), depth)
            return left - right
        raise ValueError(f"unsupported formula {formula}")


def _read_data_rows(ws: Worksheet) -> tuple[list[tuple], list[str]]:
    problems: list[str] = []
    header = tuple(c.value for c in ws[1][: len(layout.DATA_HEADERS)])
    if header != layout.DATA_HEADERS:
        problems.append(f"Data header is {header!r}")
    rows = []
    for r in range(layout.DATA_FIRST_ROW, ws.max_row + 1):
        values = tuple(ws.cell(row=r, column=c).value for c in range(1, 8))
        if all(v is None for v in values):
            continue
        rows.append((r, *values))
    return rows, problems


def _check_numbers_and_totals(
    email: str,
    workbook: Workbook,
    allowed: frozenset[str],
    source: SourceTotals,
) -> list[Finding]:
    out: list[Finding] = []

    def add(kind: str, where: str, detail: str) -> None:
        out.append(Finding(kind, email, where, detail))

    for needed in (layout.SUMMARY_SHEET, layout.DATA_SHEET):
        if needed not in workbook.sheetnames:
            add("STRUCTURE", f"sheet '{needed}'", "sheet is missing")
            return out
    data_rows, problems = _read_data_rows(workbook[layout.DATA_SHEET])
    for problem in problems:
        add("STRUCTURE", "sheet 'Data'", problem)

    seen: dict[str, dict[str, tuple[Decimal, Decimal, Decimal]]] = defaultdict(dict)
    spans: dict[str, tuple[int, int]] = {}
    for row, store, _region, week, item, *measures in data_rows:
        numbers = [_number(m) for m in measures]
        if None in numbers:
            add("ROW", "sheet 'Data'", f"row {row}: a measure is not numeric")
            continue
        if week != source.week.label:
            add("ROW", "sheet 'Data'", f"row {row}: week {week!r}, expected {source.week.label}")
        if item in seen[store]:
            add("ROW", "sheet 'Data'", f"row {row}: duplicate line item {item} for {store}")
        seen[store][item] = (numbers[0], numbers[1], numbers[2])
        first, last = spans.get(store, (row, row))
        spans[store] = (min(first, row), max(last, row))

    for store in sorted(allowed - set(seen)):
        add("STRUCTURE", "sheet 'Data'", f"no rows for entitled store {store}")
    for store in sorted(allowed & set(seen)):
        expected_rows = {
            r.line_item: (r.actual, r.budget, r.prior_year) for r in source.rows[store]
        }
        actual_rows = seen[store]
        if actual_rows != expected_rows:
            add("ROW", "sheet 'Data'", f"{store}: line items differ from the source")
        got = tuple(sum((v[i] for v in actual_rows.values()), Decimal("0.00")) for i in range(3))
        if got != source.totals[store]:
            add(
                "TOTAL", "sheet 'Data'", f"{store}: totals {got} differ from {source.totals[store]}"
            )

    evaluator = _Evaluator(workbook, layout.SUMMARY_SHEET)
    summary = workbook[layout.SUMMARY_SHEET]
    summary_stores: list[str] = []
    grand = [Decimal("0.00")] * 3
    total_row: int | None = None
    for r in range(layout.SUMMARY_FIRST_ROW, summary.max_row + 1):
        label = summary.cell(row=r, column=1).value
        if label is None:
            continue
        if label == layout.TOTAL_LABEL:
            total_row = r
            continue
        summary_stores.append(str(label))
        if label not in allowed:
            continue
        for i, col in enumerate(layout.MEASURE_SUMMARY_COLUMNS):
            formula = summary[f"{col}{r}"].value
            try:
                value = evaluator.value(layout.SUMMARY_SHEET, col, r)
            except ValueError as exc:
                add("TOTAL", "sheet 'Summary'", f"{label}: {exc}")
                continue
            grand[i] += value
            if value != source.totals[label][i]:
                add("TOTAL", "sheet 'Summary'", f"{label} {col}{r}: {value} != source")
            match = _SUM_RE.match(str(formula))
            span = spans.get(str(label))
            if match and span and match.group(1) == layout.DATA_SHEET:
                want = (layout.MEASURE_DATA_COLUMNS[i], span[0], span[1])
                if (match.group(2), int(match.group(3)), int(match.group(5))) != want:
                    add(
                        "TOTAL",
                        "sheet 'Summary'",
                        f"{label} {col}{r}: SUM range is not the data rows",
                    )
    if sorted(summary_stores) != sorted(allowed):
        add("STRUCTURE", "sheet 'Summary'", "store list differs from the entitlement")
    if total_row is None:
        add("STRUCTURE", "sheet 'Summary'", "no Total row")
    else:
        for i, col in enumerate(layout.MEASURE_SUMMARY_COLUMNS):
            try:
                value = evaluator.value(layout.SUMMARY_SHEET, col, total_row)
            except ValueError as exc:
                add("TOTAL", "sheet 'Summary'", f"Total {col}: {exc}")
                continue
            expected = sum((source.totals[s][i] for s in allowed), Decimal("0.00"))
            if value != expected or value != grand[i]:
                add("TOTAL", "sheet 'Summary'", f"Total {col}{total_row}: {value} != {expected}")
    return out


def verify_pack(item: GateItem, master: frozenset[str], source: SourceTotals) -> list[Finding]:
    """Re-read one pack from disk and the email body that travels with it."""
    findings: list[Finding] = []
    try:
        raw = item.path.read_bytes()
        workbook = load_workbook(io.BytesIO(raw))
        packages = _scan_package(raw, master)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        return [Finding("UNREADABLE", item.email, f"file {item.path.name}", str(exc))]

    located: set[str] = set()
    leaking: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for where, detail, codes in _scan_workbook(workbook, master):
        located |= codes
        bad = sorted(codes - item.allowed)
        if bad:
            leaking[where].append((detail, bad))
    for where, hits in leaking.items():
        codes_out = sorted({c for _, bad in hits for c in bad})
        first_detail, first_bad = hits[0]
        findings.append(
            Finding(
                "LEAK",
                item.email,
                where,
                f"{len(hits)} location(s) name {len(codes_out)} store(s) outside the recipient's "
                f"set, first: {first_detail} holds {first_bad[0]}",
            )
        )
    # A raw part is reported only for codes the workbook scan did not already locate, so a part
    # that repeats a located code is not listed separately; the run fails either way.
    for part, codes in packages:
        bad = sorted((codes - item.allowed) - located)
        if bad:
            findings.append(
                Finding(
                    "LEAK",
                    item.email,
                    f"package part '{part}'",
                    f"holds {', '.join(bad)} not reachable through the workbook model",
                )
            )
    for code in sorted(_codes_in(item.html, master) - item.allowed):
        findings.append(Finding("LEAK", item.email, "email body", f"mentions {code}"))
    for code in sorted(_codes_in(item.text, master) - item.allowed):
        findings.append(Finding("LEAK", item.email, "email text", f"mentions {code}"))
    findings.extend(_check_numbers_and_totals(item.email, workbook, item.allowed, source))
    return findings


def verify_all(
    items: Iterable[GateItem], master: frozenset[str], source: SourceTotals
) -> GateReport:
    findings: list[Finding] = []
    count = 0
    for item in items:
        count += 1
        findings.extend(verify_pack(item, master, source))
    return GateReport(count, tuple(findings))
