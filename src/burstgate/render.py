"""Render one recipient's pack: an XLSX built from the analyst's template, and an HTML email."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from jinja2 import Environment, StrictUndefined
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import layout
from .data import FactRow, Store, totals
from .entitle import Recipient
from .weeks import IsoWeek

MONEY_FORMAT = "#,##0.00;[Red]-#,##0.00"
_FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
INLINE_STORE_LIMIT = 12


class TemplateError(Exception):
    """The analyst's template workbook does not have the sheets the renderer needs."""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_MODIFIED_RE = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")


def _stable_xlsx_bytes(workbook: Workbook, modified: datetime) -> bytes:
    """Serialise the workbook so equal content has an equal hash.

    openpyxl stamps the wall-clock time into the modified property on save, and zip entries carry
    timestamps, so both are pinned.
    """
    raw = io.BytesIO()
    workbook.save(raw)
    stamp = modified.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw.getvalue())) as src:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in src.namelist():
                info = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                data = src.read(name)
                if name == "docProps/core.xml":
                    data = _MODIFIED_RE.sub(rb"\g<1>" + stamp + rb"\g<2>", data)
                dst.writestr(info, data)
    return out.getvalue()


def render_pack(
    template: Path,
    recipient: Recipient,
    week: IsoWeek,
    stores: Mapping[str, Store],
    facts_by_store: Mapping[str, list[FactRow]],
) -> bytes:
    """Fill the template's Data sheet, write a per-store Summary with live SUM formulas.

    openpyxl stores formulas without cached results, so the Summary totals show blank in mail
    previewers and in ``data_only`` readers until Excel recalculates the workbook."""
    workbook = load_workbook(template)
    for needed in (layout.SUMMARY_SHEET, layout.DATA_SHEET):
        if needed not in workbook.sheetnames:
            raise TemplateError(f"template {template.name} has no sheet named {needed!r}")
    data = workbook[layout.DATA_SHEET]
    summary = workbook[layout.SUMMARY_SHEET]

    # Whatever the analyst left below the header rows from a previous week goes.
    if data.max_row >= 1:
        data.delete_rows(1, data.max_row)
    if summary.max_row >= layout.SUMMARY_HEADER_ROW:
        summary.delete_rows(
            layout.SUMMARY_HEADER_ROW, summary.max_row - layout.SUMMARY_HEADER_ROW + 1
        )

    bold = Font(bold=True)
    fill = PatternFill("solid", fgColor="DDE6F0")
    for col, header in enumerate(layout.DATA_HEADERS, start=1):
        cell = data.cell(row=1, column=col, value=header)
        cell.font, cell.fill = bold, fill
    data.freeze_panes = "A2"

    row = layout.DATA_FIRST_ROW
    spans: dict[str, tuple[int, int]] = {}
    for code in recipient.stores:
        first = row
        for fact in facts_by_store[code]:
            values = (
                code,
                stores[code].region,
                fact.week,
                fact.line_item,
                fact.actual,
                fact.budget,
                fact.prior_year,
            )
            for col, value in enumerate(values, start=1):
                cell = data.cell(row=row, column=col, value=value)
                if col >= 5:
                    cell.number_format = MONEY_FORMAT
            row += 1
        spans[code] = (first, row - 1)
    for col, width in enumerate((12, 9, 11, 14, 14, 14, 14), start=1):
        data.column_dimensions[get_column_letter(col)].width = width

    summary["A2"], summary["A3"] = "Week", "Period"
    summary[layout.SUMMARY_WEEK_CELL] = week.label
    summary[layout.SUMMARY_PERIOD_CELL] = f"{week.start.isoformat()} to {week.end.isoformat()}"
    if summary["A1"].value in (None, ""):
        summary["A1"] = "Weekly store P&L pack"
        summary["A1"].font = Font(bold=True, size=14)
    for col, header in enumerate(layout.SUMMARY_HEADERS, start=1):
        cell = summary.cell(row=layout.SUMMARY_HEADER_ROW, column=col, value=header)
        cell.font, cell.fill = bold, fill
        cell.alignment = Alignment(horizontal="center")
    out_row = layout.SUMMARY_FIRST_ROW
    for code in recipient.stores:
        first, last = spans[code]
        summary.cell(row=out_row, column=1, value=code)
        summary.cell(row=out_row, column=2, value=stores[code].region)
        for data_col, sum_col in zip(
            layout.MEASURE_DATA_COLUMNS, layout.MEASURE_SUMMARY_COLUMNS, strict=True
        ):
            summary[f"{sum_col}{out_row}"] = (
                f"=SUM({layout.DATA_SHEET}!{data_col}{first}:{data_col}{last})"
            )
        summary[f"F{out_row}"] = f"=C{out_row}-D{out_row}"
        out_row += 1
    first_row, last_row = layout.SUMMARY_FIRST_ROW, out_row - 1
    summary.cell(row=out_row, column=1, value=layout.TOTAL_LABEL).font = bold
    for col in "CDE":
        summary[f"{col}{out_row}"] = f"=SUM({col}{first_row}:{col}{last_row})"
        summary[f"{col}{out_row}"].font = bold
    summary[f"F{out_row}"] = f"=C{out_row}-D{out_row}"
    summary[f"F{out_row}"].font = bold
    for r in range(first_row, out_row + 1):
        for col in "CDEF":
            summary[f"{col}{r}"].number_format = MONEY_FORMAT
    for col, width in zip("ABCDEF", (12, 9, 16, 16, 16, 20), strict=True):
        summary.column_dimensions[col].width = width

    stamp = datetime(week.end.year, week.end.month, week.end.day, 23, 59, 59, tzinfo=UTC)
    props = workbook.properties
    props.title = f"Store P&L pack {week.label}"
    props.subject = f"Weekly store P&L, {week.label}"
    props.creator = "burstgate"
    props.lastModifiedBy = "burstgate"
    props.description = f"{len(recipient.stores)} store(s)"
    props.keywords = week.label
    props.created = props.modified = stamp.replace(tzinfo=None)
    return _stable_xlsx_bytes(workbook, stamp)


_EMAIL_HTML = """\
<html><body style="font-family: Arial, sans-serif; font-size: 14px;">
<p>Hello {{ people | join(' and ') }},</p>
<p>Your store P&amp;L pack for {{ week }} ({{ start }} to {{ end }}) is attached. It covers
{{ stores | length }} store{{ '' if stores | length == 1 else 's' }}.</p>
{% if stores | length <= limit %}
<table cellpadding="4" style="border-collapse: collapse;">
<tr><th align="left">Store</th><th align="right">Actual</th><th align="right">Budget</th></tr>
{% for s in stores %}
<tr><td>{{ s.code }}</td><td align="right">{{ s.actual }}</td>
<td align="right">{{ s.budget }}</td></tr>
{% endfor %}
</table>
{% endif %}
<p>Total actual {{ total_actual }}, budget {{ total_budget }}.</p>
<p>The workbook has a Summary sheet (live SUM formulas) and a Data sheet.</p>
</body></html>
"""

_EMAIL_ENV = Environment(autoescape=True, undefined=StrictUndefined, keep_trailing_newline=True)
_EMAIL_TEMPLATE = _EMAIL_ENV.from_string(_EMAIL_HTML)


def _money(value: Decimal) -> str:
    return format(value, ",.2f")


def render_email(
    recipient: Recipient, week: IsoWeek, facts_by_store: Mapping[str, list[FactRow]]
) -> tuple[str, str]:
    """Return ``(html, plain_text)`` for the recipient, built from their stores only."""
    rows = []
    grand_actual = grand_budget = Decimal("0.00")
    for code in recipient.stores:
        actual, budget, _ = totals(facts_by_store[code])
        grand_actual += actual
        grand_budget += budget
        rows.append({"code": code, "actual": _money(actual), "budget": _money(budget)})
    html = _EMAIL_TEMPLATE.render(
        people=recipient.people,
        week=week.label,
        start=week.start.isoformat(),
        end=week.end.isoformat(),
        stores=rows,
        limit=INLINE_STORE_LIMIT,
        total_actual=_money(grand_actual),
        total_budget=_money(grand_budget),
    )
    text = (
        f"Your store P&L pack for {week.label} ({week.start.isoformat()} to "
        f"{week.end.isoformat()}) is attached. It covers {len(rows)} store(s). "
        f"Total actual {_money(grand_actual)}, budget {_money(grand_budget)}."
    )
    return html, text
