from __future__ import annotations

import email
from collections import Counter
from dataclasses import replace
from decimal import Decimal
from email import policy
from hashlib import sha256

import pytest
from helpers import W47, clock, mini_config, mini_totals, read_csv_facts, read_data_rows
from openpyxl import load_workbook

from burstgate.data import DataError, facts_for_week, load_facts
from burstgate.entitle import load_roster, resolve
from burstgate.gate import GateFailure
from burstgate.pipeline import derive_run_id, execute, message_id_for, prepare
from burstgate.render import render_pack
from burstgate.transport import CrashError, FakeTransport, FileTransport
from burstgate.weeks import IsoWeek

# -- full chain: the acceptance scenarios ---------------------------------------------------


def test_exactly_131_packs_by_role(chain_run):
    _run_id, inputs, packs, report = chain_run
    assert report.ok and report.checked == 131 and len(packs) == 131
    roles = Counter(r.primary_role for r in inputs.resolution.recipients)
    assert roles == {"store_manager": 119, "regional_manager": 8, "executive": 4}
    assert len({p.path for p in packs}) == 131
    assert all(p.path.exists() for p in packs)


def test_acting_r3_manager_has_one_pack_with_s012_and_every_open_r3_store(chain_run):
    _run_id, inputs, packs, _ = chain_run
    pack = next(p for p in packs if p.email == "m012@stores.example.com")
    r3 = {c for c, s in inputs.stores.items() if s.region == "R3" and s.open_during(W47)}
    assert set(pack.stores) == r3 and "S-012" in pack.stores
    assert {r[0] for r in read_data_rows(pack.path)} == r3
    assert sum(p.email == "m012@stores.example.com" for p in packs) == 1


def test_m031_pack_is_s071_only_and_s099_is_in_no_pack(chain_run):
    _run_id, _inputs, packs, _ = chain_run
    pack = next(p for p in packs if p.email == "m031@stores.example.com")
    assert {r[0] for r in read_data_rows(pack.path)} == {"S-071"}
    assert not any("S-099" in p.stores for p in packs)


def test_m031_pack_as_of_week_45_is_s044_only(chain, chain_run):
    _run_id, inputs, _packs, _ = chain_run
    stores = inputs.stores
    w45 = IsoWeek.parse("2026-W45")
    res = resolve(load_roster(chain.roster, stores), stores, w45)
    mover = next(r for r in res.recipients if r.email == "m031@stores.example.com")
    by_store = facts_for_week(load_facts(chain.facts, stores), w45)
    raw = render_pack(chain.template, mover, w45, stores, by_store)
    out = chain.directory / "w45.xlsx"
    out.write_bytes(raw)
    assert {r[0] for r in read_data_rows(out)} == {"S-044"}


def test_s099_is_excluded_from_its_regions_totals(chain, chain_run):
    _run_id, inputs, packs, _ = chain_run
    source = read_csv_facts(chain.facts, "2026-W47")  # independent CSV reader
    assert "S-099" not in source
    region = inputs.stores["S-099"].region
    open_in_region = {c for c, s in inputs.stores.items() if s.region == region and c != "S-099"}
    # The pack that covers the whole region: the one holding every open store of it, and no others.
    regional = [p for p in packs if set(p.stores) == open_in_region]
    assert len(regional) == 1
    pack = regional[0]
    assert "S-099" not in pack.stores
    total = Decimal("0.00")
    for row in read_data_rows(pack.path):
        total += Decimal(str(row[4]))
    assert total == sum((a for code in open_in_region for a, _, _ in source[code]), Decimal("0.00"))


def test_every_packs_per_store_actuals_equal_the_source_to_the_cent(chain, chain_run):
    _run_id, _inputs, packs, _ = chain_run
    source = read_csv_facts(chain.facts, "2026-W47")  # independent CSV reader
    checked = 0
    for pack in packs:
        per_store: dict[str, Decimal] = {}
        for row in read_data_rows(pack.path):
            per_store[row[0]] = per_store.get(row[0], Decimal("0.00")) + Decimal(str(row[4]))
        for store, got in per_store.items():
            assert got == sum((a for a, _, _ in source[store]), Decimal("0.00"))
            checked += 1
    assert checked == sum(len(p.stores) for p in packs)


def test_executive_grand_total_equals_the_sum_over_all_open_stores(chain, chain_run):
    _run_id, inputs, packs, _ = chain_run
    source = read_csv_facts(chain.facts, "2026-W47")
    open_total = sum((a for rows in source.values() for a, _, _ in rows), Decimal("0.00"))
    assert len(source) == 119
    pack = next(p for p in packs if p.email == "exec1@hq.example.com")
    summary = load_workbook(pack.path)["Summary"]
    total_row = max(r for r in range(6, summary.max_row + 1) if summary.cell(r, 1).value == "Total")
    assert summary[f"C{total_row}"].value == f"=SUM(C6:C{total_row - 1})"
    rows_total = sum((Decimal(str(r[4])) for r in read_data_rows(pack.path)), Decimal("0.00"))
    assert rows_total == open_total


def test_dirty_template_fails_with_leak_naming_lookup_and_sends_nothing(chain, chain_cfg, ledger):
    transport = FakeTransport()
    cfg = replace(chain_cfg, template=chain.template_dirty, run_id="dirty")
    with pytest.raises(GateFailure) as failure:
        execute(cfg, transport, ledger, clock)
    text = failure.value.report.render()
    assert "LEAK sheet 'lookup' (hidden): 131 packs affected" in text
    assert transport.messages == []
    assert ledger.counts("dirty") == {"rendered": 131, "verified": 0, "sent": 0}


def test_duplicate_fact_file_fails_validation_and_renders_nothing(chain, chain_cfg, tmp_path):
    cfg = replace(chain_cfg, facts=chain.facts_duplicate, workdir=tmp_path / "w")
    with pytest.raises(DataError, match="store S-005 week 2026-W47 line item labour"):
        prepare(cfg)
    assert not (tmp_path / "w").exists()


def test_crash_after_57_sends_resumes_with_exactly_the_remaining_74(chain_cfg, ledger):
    transport = FakeTransport(crash_after=57)
    cfg = replace(chain_cfg, run_id="crash")
    with pytest.raises(CrashError):
        execute(cfg, transport, ledger, clock)
    assert len(transport.messages) == 57
    assert ledger.counts("crash") == {"rendered": 0, "verified": 74, "sent": 57}

    transport.disarm()
    result = execute(cfg, transport, ledger, clock)
    assert (result.sent, result.skipped, result.reconciled) == (74, 57, 0)
    assert len(transport.messages) == 131
    assert len({m["Message-ID"] for m in transport.messages}) == 131
    assert max(Counter(m["To"] for m in transport.messages).values()) == 1
    assert ledger.counts("crash") == {"rendered": 0, "verified": 0, "sent": 131}

    again = execute(cfg, transport, ledger, clock)
    assert (again.sent, again.skipped) == (0, 131)
    assert len(transport.messages) == 131


def test_file_transport_writes_131_eml_files_matching_the_ledger(chain_cfg, tmp_path, ledger):
    out = tmp_path / "out"
    cfg = replace(chain_cfg, run_id="files")
    result = execute(cfg, FileTransport(out), ledger, clock)
    assert result.sent == 131
    files = sorted(out.glob("*.eml"))
    assert len(files) == 131
    by_recipient = {r.recipient: r for r in ledger.rows("files")}
    for path in files:
        msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
        (attachment,) = list(msg.iter_attachments())
        digest = sha256(attachment.get_payload(decode=True)).hexdigest()
        row = by_recipient[msg["To"]]
        assert digest == row.sha256 == msg["X-Burstgate-Attachment-SHA256"]
        assert msg["Message-ID"] == row.message_id
        assert row.state == "sent"


# -- mini chain: hand-computed values and edge cases ---------------------------------------------


def test_mini_totals_tie_to_hand_computed_values(mini, tmp_path):
    cfg = mini_config(mini, tmp_path / "w")
    _run_id, _inputs, packs, report = prepare(cfg)
    assert report.ok and len(packs) == 6
    erin = next(p for p in packs if p.email == "erin@x.test")
    sheet = load_workbook(erin.path)["Data"]
    per_store: dict[str, Decimal] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        per_store[row[0]] = per_store.get(row[0], Decimal(0)) + Decimal(str(row[4]))
    assert per_store == {f"S-00{k}": mini_totals(k)[0] for k in (1, 2, 6)}
    assert per_store["S-006"] == Decimal(4828)


def test_message_ids_are_deterministic_per_run_and_recipient(mini, tmp_path):
    cfg = mini_config(mini, tmp_path / "w", run_id="r1")
    first = {p.email: p.message_id for p in prepare(cfg)[2]}
    again = {p.email: p.message_id for p in prepare(cfg)[2]}
    other = {p.email: p.message_id for p in prepare(replace(cfg, run_id="r2"))[2]}
    assert first == again
    assert first["dan@x.test"] != other["dan@x.test"]
    assert first["dan@x.test"] == message_id_for("r1", "dan@x.test")
    assert len(set(first.values())) == 6


def test_run_id_follows_the_inputs(mini, tmp_path):
    cfg = mini_config(mini, tmp_path / "w")
    first = derive_run_id(cfg)
    assert first.startswith("2026-W47-") and derive_run_id(cfg) == first
    mini["roster"].write_text(
        mini["roster"].read_text() + "z,z@x.test,executive,all,,2025-01-01,\n"
    )
    assert derive_run_id(cfg) != first


def test_sent_but_not_recorded_is_reconciled_from_the_transport_log(mini, tmp_path, ledger):
    cfg = mini_config(mini, tmp_path / "w", run_id="rec")
    transport = FakeTransport(crash_after=2, crash_mode="after")
    with pytest.raises(CrashError):
        execute(cfg, transport, ledger, clock)
    assert len(transport.messages) == 3  # the third was accepted, then the process died
    assert ledger.counts("rec")["sent"] == 2

    transport.disarm()
    result = execute(cfg, transport, ledger, clock)
    assert (result.sent, result.skipped, result.reconciled) == (3, 2, 1)
    assert len(transport.messages) == 6
    assert Counter(m["To"] for m in transport.messages) == dict.fromkeys(
        ("alice@x.test", "bob@x.test", "carol@x.test", "dan@x.test", "erin@x.test", "fran@x.test"),
        1,
    )
    reconciled = [r for r in ledger.rows("rec") if r.reconciled]
    assert len(reconciled) == 1


def test_one_bad_pack_blocks_every_send(mini, tmp_path, ledger):
    """Dirty template: nothing goes out, even for packs that would have been fine."""
    cfg = mini_config(mini, tmp_path / "w", run_id="dirty")
    cfg = replace(cfg, template=mini["template_dirty"])
    transport = FakeTransport()
    with pytest.raises(GateFailure) as failure:
        execute(cfg, transport, ledger, clock)
    assert transport.messages == []
    # fran (all stores) holds every code but S-005, which the dirty lookup sheet also lists
    assert len(failure.value.report.leaks) == 6


def test_a_pack_changed_after_verification_is_never_sent(mini, tmp_path, ledger):
    cfg = mini_config(mini, tmp_path / "w", run_id="tamper")

    class Tamper(FakeTransport):
        def send(self, message):
            for path in (tmp_path / "w" / "tamper" / "packs").glob("*.xlsx"):
                if path.name > "2026-W47-bob" and not path.read_bytes().endswith(b"!"):
                    path.write_bytes(path.read_bytes() + b"!")
            super().send(message)

    transport = Tamper()
    with pytest.raises(RuntimeError, match="changed after verification"):
        execute(cfg, transport, ledger, clock)
    assert len(transport.messages) == 1


def test_message_headers_and_attachment(mini, tmp_path, ledger):
    cfg = mini_config(mini, tmp_path / "w", run_id="hdr")
    transport = FakeTransport()
    execute(cfg, transport, ledger, clock)
    msg = next(m for m in transport.messages if m["To"] == "dan@x.test")
    assert msg["Subject"] == "Store P&L pack 2026-W47"
    assert msg["X-Burstgate-Run"] == "hdr"
    assert msg["Date"] == "Mon, 23 Nov 2026 06:00:00 +0000"
    (attachment,) = list(msg.iter_attachments())
    assert attachment.get_filename() == "2026-W47-dan_x_test.xlsx"
    assert attachment.get_content_type().endswith("spreadsheetml.sheet")
    body = msg.get_body(preferencelist=("html",)).get_content()
    assert "S-003" in body and "S-001" not in body


def test_rendering_twice_gives_identical_bytes(mini, tmp_path):
    """openpyxl stamps the wall clock on save; the pack hash must not depend on it."""
    cfg = mini_config(mini, tmp_path / "w", run_id="det")
    first = {p.email: p.sha256 for p in prepare(cfg)[2]}
    second = {p.email: p.sha256 for p in prepare(replace(cfg, run_id="det"))[2]}
    assert first == second


def test_fixed_rerun_does_not_verify_rows_of_the_failed_dirty_attempt(mini, tmp_path, ledger):
    cfg = mini_config(mini, tmp_path / "w", run_id="same")
    dirty = replace(cfg, template=mini["template_dirty"])
    with pytest.raises(GateFailure):
        execute(dirty, FakeTransport(), ledger, clock)
    assert ledger.counts("same") == {"rendered": 6, "verified": 0, "sent": 0}

    transport = FakeTransport()
    result = execute(cfg, transport, ledger, clock)
    assert result.sent == 6 and len(transport.messages) == 6
    rows = ledger.rows("same")
    assert len(rows) == 12
    sent_hashes = {r.sha256 for r in rows if r.state == "sent"}
    assert len(sent_hashes) == 6
    assert {r.state for r in rows if r.sha256 not in sent_hashes} == {"rendered"}
    assert ledger.counts("same") == {"rendered": 6, "verified": 0, "sent": 6}
