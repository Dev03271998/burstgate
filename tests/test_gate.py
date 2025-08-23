from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from helpers import W47
from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.workbook.defined_name import DefinedName

from burstgate.data import facts_for_week, load_facts, load_stores
from burstgate.entitle import load_roster, resolve
from burstgate.gate import GateItem, SourceTotals, verify_all, verify_pack
from burstgate.render import render_email, render_pack


@pytest.fixture
def env(mini, tmp_path):
    stores = load_stores(mini["stores"])
    by_store = facts_for_week(load_facts(mini["facts"], stores), W47)
    res = resolve(load_roster(mini["roster"], stores), stores, W47)
    recipients = {r.email: r for r in res.recipients}
    return {
        "master": frozenset(stores),
        "source": SourceTotals.build(by_store, W47),
        "stores": stores,
        "by_store": by_store,
        "recipients": recipients,
        "template": mini["template"],
        "dir": tmp_path,
    }


def make_item(env, email="dan@x.test", mutate=None, html=None) -> GateItem:
    recipient = env["recipients"][email]
    raw = render_pack(env["template"], recipient, W47, env["stores"], env["by_store"])
    path: Path = env["dir"] / f"{email}.xlsx"
    path.write_bytes(raw)
    if mutate:
        workbook = load_workbook(path)
        mutate(workbook)
        workbook.save(path)
    page = html if html is not None else render_email(recipient, W47, env["by_store"])[0]
    return GateItem(email, path, frozenset(recipient.stores), page)


def run(env, item):
    return verify_pack(item, env["master"], env["source"])


def test_clean_pack_passes(env):
    assert run(env, make_item(env)) == []


def test_every_clean_recipient_passes_verify_all(env):
    items = [make_item(env, email) for email in env["recipients"]]
    report = verify_all(items, env["master"], env["source"])
    assert report.ok and report.checked == 6
    assert report.render() == "GATE PASSED: 6 packs re-read, no findings"


def test_hidden_sheet_with_foreign_store_is_a_leak_naming_the_sheet(env):
    def mutate(wb):
        ws = wb.create_sheet("lookup")
        ws["A1"] = "S-001"
        ws.sheet_state = "hidden"

    findings = run(env, make_item(env, mutate=mutate))
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "sheet 'lookup' (hidden)")]
    assert "S-001" in findings[0].detail


def test_very_hidden_sheet_is_scanned(env):
    def mutate(wb):
        ws = wb.create_sheet("vault")
        ws["C9"] = "see S-001 for details"
        ws.sheet_state = "veryHidden"

    findings = run(env, make_item(env, mutate=mutate))
    assert findings[0].where == "sheet 'vault' (veryHidden)"
    assert "C9" in findings[0].detail


def test_own_store_codes_in_extra_places_are_not_leaks(env):
    def mutate(wb):
        wb[wb.sheetnames[1]]["I1"] = "S-003 note"
        wb.create_sheet("notes")["A1"] = "S-004"

    assert run(env, make_item(env, mutate=mutate)) == []


def test_unknown_codes_that_are_not_in_the_master_are_ignored(env):
    def mutate(wb):
        wb.create_sheet("notes")["A1"] = "S-999 and S-1234"

    assert run(env, make_item(env, mutate=mutate)) == []


def test_defined_name_leak(env):
    def mutate(wb):
        wb.defined_names["secret"] = DefinedName("secret", attr_text='"S-001"')

    findings = run(env, make_item(env, mutate=mutate))
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "defined name 'secret'")]


def test_comment_leak(env):
    def mutate(wb):
        wb["Data"]["A2"].comment = Comment("moved from S-001", "analyst")

    findings = run(env, make_item(env, mutate=mutate))
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "comment on sheet 'Data'")]


def test_header_footer_leak(env):
    def mutate(wb):
        wb["Summary"].oddFooter.left.text = "copy of S-002"

    findings = run(env, make_item(env, mutate=mutate))
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "footer of sheet 'Summary'")]


def test_document_property_leak(env):
    def mutate(wb):
        wb.properties.keywords = "S-001"

    findings = run(env, make_item(env, mutate=mutate))
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "document properties")]


def test_sheet_name_leak(env):
    def mutate(wb):
        wb.create_sheet("S-001 backup")

    findings = run(env, make_item(env, mutate=mutate))
    assert findings[0].kind == "LEAK" and findings[0].where == "sheet 'S-001 backup'"


def test_data_rows_of_a_foreign_store_are_a_leak(env):
    def mutate(wb):
        ws = wb["Data"]
        ws["A2"] = "S-001"

    findings = run(env, make_item(env, mutate=mutate))
    assert any(f.kind == "LEAK" and f.where == "sheet 'Data'" for f in findings)


def test_part_hidden_from_the_workbook_model_is_caught_in_the_raw_package(env):
    item = make_item(env)
    with zipfile.ZipFile(item.path, "a") as archive:
        archive.writestr("customXml/item1.xml", "<x>S-001</x>")
    findings = run(env, item)
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "package part 'customXml/item1.xml'")]


def test_email_body_leak(env):
    item = make_item(env, html="<p>Your stores, and S-001 too</p>")
    findings = run(env, item)
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "email body")]


def test_plain_text_alternative_leak(env):
    item = make_item(env)
    item = GateItem(item.email, item.path, item.allowed, item.html, "Your pack, and S-001 too")
    findings = run(env, item)
    assert [(f.kind, f.where) for f in findings] == [("LEAK", "email text")]


def test_one_cent_difference_in_a_data_cell_fails_the_tie(env):
    def mutate(wb):
        ws = wb["Data"]
        ws["E2"] = ws["E2"].value + 0.01

    findings = run(env, make_item(env, mutate=mutate))
    kinds = {f.kind for f in findings}
    assert {"ROW", "TOTAL"} <= kinds
    assert any("S-003" in f.detail for f in findings)


def test_summary_sum_range_that_skips_a_row_fails(env):
    def mutate(wb):
        ws = wb["Summary"]
        ws["C6"] = "=SUM(Data!E2:E8)"

    findings = run(env, make_item(env, mutate=mutate))
    assert any(f.kind == "TOTAL" and f.where == "sheet 'Summary'" for f in findings)


def test_hardcoded_summary_value_that_matches_is_still_checked_for_the_total(env):
    def mutate(wb):
        wb["Summary"]["C8"] = 1.0  # overwrite the Total row's actual

    findings = run(env, make_item(env, mutate=mutate))
    assert any(f.kind == "TOTAL" and "Total C8" in f.detail for f in findings)


def test_missing_store_rows_are_a_structure_failure(env):
    def mutate(wb):
        wb["Data"].delete_rows(10, 8)  # all of S-004

    findings = run(env, make_item(env, mutate=mutate))
    assert any(f.kind == "STRUCTURE" and "S-004" in f.detail for f in findings)


def test_unreadable_file_is_reported_not_raised(env):
    item = make_item(env)
    item.path.write_bytes(b"not a zip")
    findings = run(env, item)
    assert [f.kind for f in findings] == ["UNREADABLE"]


def test_report_groups_leaks_by_container_and_counts_packs(env):
    def mutate(wb):
        ws = wb.create_sheet("lookup")
        ws["A1"] = "S-001"
        ws["A2"] = "S-002"
        ws.sheet_state = "hidden"

    items = [make_item(env, e, mutate) for e in ("dan@x.test", "alice@x.test")]
    report = verify_all(items, env["master"], env["source"])
    assert not report.ok
    lines = report.render().splitlines()
    assert lines[0] == "GATE FAILED: 2 finding(s) across 2 packs"
    assert lines[1].startswith("LEAK sheet 'lookup' (hidden): 2 packs affected")
    assert len(report.leaks) == 2


@pytest.mark.parametrize(
    "mine,other",
    [("ST0042", "ST0043"), ("S-1042", "S-1043"), ("N7", "N70"), ("store.9", "store.10")],
)
def test_leaks_are_found_for_any_store_code_format(env, tmp_path, mine, other):
    """The gate builds its search from the master, so it does not depend on the S-ddd shape."""
    from openpyxl import Workbook

    master = frozenset({mine, other})
    for placed, expect_leak in ((other, True), (mine, False), (other + "9", False)):
        wb = Workbook()
        wb.active.title = "Summary"
        wb.create_sheet("Data")
        hidden = wb.create_sheet("lookup")
        hidden["A1"] = f"x {placed}"
        hidden.sheet_state = "hidden"
        path = tmp_path / f"{placed}.xlsx"
        wb.save(path)
        item = GateItem("a@x.test", path, frozenset({mine}), "<p></p>")
        findings = verify_pack(item, master, env["source"])
        leaks = [f for f in findings if f.kind == "LEAK"]
        assert bool(leaks) is expect_leak, (placed, leaks)
        if expect_leak:
            assert leaks[0].where == "sheet 'lookup' (hidden)" and other in leaks[0].detail
