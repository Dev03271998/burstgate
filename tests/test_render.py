from __future__ import annotations

import re
import zipfile
from decimal import Decimal

import pytest
from helpers import W47, mini_totals, read_data_rows
from openpyxl import load_workbook

from burstgate import layout
from burstgate.data import facts_for_week, load_facts, load_stores
from burstgate.entitle import Recipient, load_roster, resolve
from burstgate.render import TemplateError, render_email, render_pack, sha256_hex


@pytest.fixture
def parts(mini):
    stores = load_stores(mini["stores"])
    by_store = facts_for_week(load_facts(mini["facts"], stores), W47)
    res = resolve(load_roster(mini["roster"], stores), stores, W47)
    return stores, by_store, {r.email: r for r in res.recipients}


def _render(mini, parts, email, template=None):
    stores, by_store, recipients = parts
    return render_pack(template or mini["template"], recipients[email], W47, stores, by_store)


def test_data_sheet_has_only_the_recipients_rows_in_store_then_line_item_order(
    mini, parts, tmp_path
):
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "dan@x.test"))
    rows = read_data_rows(path)
    assert len(rows) == 16
    assert [r[0] for r in rows] == ["S-003"] * 8 + ["S-004"] * 8
    assert [r[3] for r in rows[:8]][:3] == ["revenue", "cogs", "labour"]
    assert rows[0] == ("S-003", "R2", "2026-W47", "revenue", 300, 310, 295)


def test_summary_formulas_are_sum_over_exactly_each_stores_data_rows(mini, parts, tmp_path):
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "erin@x.test"))
    workbook = load_workbook(path)
    data, summary = workbook[layout.DATA_SHEET], workbook[layout.SUMMARY_SHEET]
    store_rows: dict[str, list[int]] = {}
    for r in range(2, data.max_row + 1):
        store_rows.setdefault(data.cell(row=r, column=1).value, []).append(r)
    seen = 0
    for r in range(layout.SUMMARY_FIRST_ROW, summary.max_row + 1):
        store = summary.cell(row=r, column=1).value
        if store == "Total":
            assert summary[f"C{r}"].value == f"=SUM(C6:C{r - 1})"
            continue
        first, last = store_rows[store][0], store_rows[store][-1]
        assert last - first + 1 == len(store_rows[store]) == 8
        assert summary[f"C{r}"].value == f"=SUM(Data!E{first}:E{last})"
        assert summary[f"D{r}"].value == f"=SUM(Data!F{first}:F{last})"
        assert summary[f"E{r}"].value == f"=SUM(Data!G{first}:G{last})"
        assert summary[f"F{r}"].value == f"=C{r}-D{r}"
        seen += 1
    assert seen == 3


def test_document_properties_and_header_cells(mini, parts, tmp_path):
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "alice@x.test"))
    workbook = load_workbook(path)
    props = workbook.properties
    assert props.title == "Store P&L pack 2026-W47"
    assert props.creator == "burstgate"
    assert props.description == "1 store(s)"
    assert props.created.isoformat() == "2026-11-22T23:59:59"
    summary = workbook[layout.SUMMARY_SHEET]
    assert summary["B2"].value == "2026-W47"
    assert summary["B3"].value == "2026-11-16 to 2026-11-22"
    assert summary["A1"].value == "Weekly store P&L pack"  # kept from the template


def test_render_is_byte_deterministic(mini, parts):
    assert sha256_hex(_render(mini, parts, "dan@x.test")) == sha256_hex(
        _render(mini, parts, "dan@x.test")
    )
    assert sha256_hex(_render(mini, parts, "dan@x.test")) != sha256_hex(
        _render(mini, parts, "alice@x.test")
    )


def test_zip_entries_have_fixed_timestamps(mini, parts, tmp_path):
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "alice@x.test"))
    with zipfile.ZipFile(path) as archive:
        assert {i.date_time for i in archive.infolist()} == {(2026, 1, 1, 0, 0, 0)}


def test_stale_rows_in_the_template_are_cleared(mini, parts, tmp_path):
    stale = load_workbook(mini["template"])
    stale[layout.DATA_SHEET]["A2"] = "S-999"
    stale[layout.DATA_SHEET]["A40"] = "left over"
    stale[layout.SUMMARY_SHEET]["A9"] = "left over"
    stale.save(tmp_path / "stale.xlsx")
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "alice@x.test", tmp_path / "stale.xlsx"))
    assert len(read_data_rows(path)) == 8
    texts = {c.value for ws in load_workbook(path).worksheets for r in ws.iter_rows() for c in r}
    assert "left over" not in texts and "S-999" not in texts


def test_template_without_data_sheet_is_rejected(mini, parts, tmp_path):
    broken = load_workbook(mini["template"])
    broken.remove(broken[layout.DATA_SHEET])
    broken.save(tmp_path / "broken.xlsx")
    with pytest.raises(TemplateError, match="no sheet named 'Data'"):
        _render(mini, parts, "alice@x.test", tmp_path / "broken.xlsx")


def test_hidden_template_sheet_survives_rendering(mini, parts, tmp_path):
    """Render does not sanitise the template; catching its content is the gate's job."""
    path = tmp_path / "p.xlsx"
    path.write_bytes(_render(mini, parts, "alice@x.test", mini["template_dirty"]))
    workbook = load_workbook(path)
    assert workbook["lookup"].sheet_state == "hidden"


def test_email_body_lists_only_the_recipients_stores_and_exact_totals(parts):
    stores, by_store, recipients = parts
    html, text = render_email(recipients["dan@x.test"], W47, by_store)
    assert set(re.findall(r"S-\d{3}", html)) == {"S-003", "S-004"}
    actual = sum((mini_totals(k)[0] for k in (3, 4)), Decimal(0))
    assert f"Total actual {actual:,.2f}" in html
    assert "2 stores" in html
    assert "2 store(s)" in text


def test_email_body_for_many_stores_omits_the_table(parts):
    stores, by_store, recipients = parts
    html, _ = render_email(recipients["fran@x.test"], W47, by_store)
    assert "S-001" in html  # 5 stores, still inline
    big = Recipient("x@x.test", ("x",), ("executive",), tuple(by_store) * 3)
    html_big, _ = render_email(big, W47, by_store)
    assert "<table" not in html_big


def test_email_escapes_people_names(parts):
    _, by_store, _ = parts
    rec = Recipient("x@x.test", ("<b>Bob</b>",), ("store_manager",), ("S-001",))
    html, _ = render_email(rec, W47, by_store)
    assert "&lt;b&gt;Bob&lt;/b&gt;" in html
