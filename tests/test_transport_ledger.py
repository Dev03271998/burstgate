from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path

import pytest

from burstgate.ledger import Ledger
from burstgate.transport import (
    CrashError,
    FakeTransport,
    FileTransport,
    SmtpConfig,
    SmtpTransport,
    from_spec,
)


def message(to: str, mid: str, run: str = "") -> EmailMessage:
    msg = EmailMessage()
    msg["To"], msg["Message-ID"], msg["Subject"] = to, mid, "s"
    if run:
        msg["X-Burstgate-Run"] = run
    msg.set_content("body")
    return msg


def test_fake_transport_crashes_before_accepting():
    fake = FakeTransport(crash_after=2)
    fake.send(message("a@x.test", "<1@t>"))
    fake.send(message("b@x.test", "<2@t>"))
    with pytest.raises(CrashError):
        fake.send(message("c@x.test", "<3@t>"))
    assert fake.sent_message_ids() == {"<1@t>", "<2@t>"}
    fake.disarm()
    fake.send(message("c@x.test", "<3@t>"))
    assert len(fake.messages) == 3


def test_fake_transport_after_mode_accepts_then_dies():
    fake = FakeTransport(crash_after=1, crash_mode="after")
    fake.send(message("a@x.test", "<1@t>"))
    with pytest.raises(CrashError):
        fake.send(message("b@x.test", "<2@t>"))
    assert fake.sent_message_ids() == {"<1@t>", "<2@t>"}


def test_fake_transport_rejects_unknown_mode():
    with pytest.raises(ValueError):
        FakeTransport(crash_mode="sideways")


def test_file_transport_writes_eml_and_reads_its_own_sent_log(tmp_path):
    transport = FileTransport(tmp_path / "out")
    transport.send(message("Dan.Smith@x.test", "<abc@t>"))
    files = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert (
        len(files) == 1 and files[0].startswith("dan_smith_x_test.") and files[0].endswith(".eml")
    )
    assert transport.sent_message_ids() == {"<abc@t>"}
    assert FileTransport(tmp_path / "out").sent_message_ids() == {"<abc@t>"}


def test_file_transport_overwrites_atomically_without_leaving_parts(tmp_path):
    transport = FileTransport(tmp_path)
    transport.send(message("a@x.test", "<1@t>"))
    transport.send(message("a@x.test", "<1@t>"))
    assert len(list(tmp_path.iterdir())) == 1
    assert [p.suffix for p in tmp_path.iterdir()] == [".eml"]


def test_file_transport_keeps_each_weeks_message_in_a_shared_directory(tmp_path):
    transport = FileTransport(tmp_path)
    transport.send(message("a@x.test", "<w46@t>", run="2026-W46-aaaa1111"))
    transport.send(message("a@x.test", "<w47@t>", run="2026-W47-bbbb2222"))
    names = sorted(p.name for p in tmp_path.glob("*.eml"))
    assert len(names) == 2 and any("2026_w46" in n for n in names)
    assert transport.sent_message_ids() == {"<w46@t>", "<w47@t>"}


def test_smtp_config_from_env():
    cfg = SmtpConfig.from_env(
        {
            "BURSTGATE_SMTP_HOST": "mail.x.test",
            "BURSTGATE_SMTP_PORT": "2525",
            "BURSTGATE_SMTP_STARTTLS": "0",
            "BURSTGATE_SMTP_USER": "u",
        }
    )
    assert (cfg.host, cfg.port, cfg.starttls, cfg.user) == ("mail.x.test", 2525, False, "u")
    assert cfg.sent_log == Path("burstgate-smtp-sent.log")


def test_smtp_config_requires_a_host():
    with pytest.raises(ValueError, match="BURSTGATE_SMTP_HOST"):
        SmtpConfig.from_env({})


def test_smtp_sent_log_is_the_reconciliation_source(tmp_path):
    cfg = SmtpConfig("h", 25, None, None, False, tmp_path / "sent.log")
    transport = SmtpTransport(cfg)
    assert transport.sent_message_ids() == set()
    cfg.sent_log.write_text("<1@t>\n<2@t>\n\n")
    assert transport.sent_message_ids() == {"<1@t>", "<2@t>"}


def test_from_spec(tmp_path):
    assert isinstance(from_spec(f"file:{tmp_path / 'o'}"), FileTransport)
    for bad in ("file:", "carrier-pigeon"):
        with pytest.raises(ValueError, match="unknown transport"):
            from_spec(bad)


def test_ledger_states_only_move_forward(ledger):
    ledger.record_rendered("r", "a@x.test", "h1", "<1@t>", "/p/a.xlsx")
    assert ledger.counts("r") == {"rendered": 1, "verified": 0, "sent": 0}
    ledger.mark_sent("r", "a@x.test", "h1", "t")  # not verified yet: no effect
    assert ledger.counts("r")["sent"] == 0
    assert ledger.mark_verified("r", [("a@x.test", "h1")]) == 1
    ledger.mark_sent("r", "a@x.test", "h1", "t0")
    ledger.record_rendered("r", "a@x.test", "h1", "<1@t>", "/p/a.xlsx")  # re-render: no downgrade
    assert ledger.mark_verified("r", [("a@x.test", "h1")]) == 0
    assert ledger.counts("r") == {"rendered": 0, "verified": 0, "sent": 1}
    assert ledger.sent("r")["a@x.test"].sent_at == "t0"


def test_ledger_is_keyed_by_run_recipient_and_sha(ledger):
    ledger.record_rendered("r", "a@x.test", "h1", "<1@t>", "p")
    ledger.record_rendered("r", "a@x.test", "h2", "<1@t>", "p")
    ledger.record_rendered("r2", "a@x.test", "h1", "<9@t>", "p")
    assert [r.sha256 for r in ledger.rows("r")] == ["h1", "h2"]
    assert len(ledger.rows("r2")) == 1


def test_ledger_persists_across_connections(tmp_path):
    path = tmp_path / "sub" / "l.sqlite"
    with Ledger(path) as first:
        first.record_rendered("r", "a@x.test", "h", "<1@t>", "p")
        first.mark_verified("r", [("a@x.test", "h")])
        first.mark_sent("r", "a@x.test", "h", "t", reconciled=True)
    with Ledger(path) as second:
        row = second.sent("r")["a@x.test"]
        assert row.reconciled and row.message_id == "<1@t>"


def test_mark_verified_promotes_only_the_given_packs(ledger):
    ledger.record_rendered("r", "a@x.test", "old", "<1@t>", "p")  # failed attempt, other hash
    ledger.record_rendered("r", "a@x.test", "new", "<1@t>", "p")
    ledger.record_rendered("r", "b@x.test", "h", "<2@t>", "p")
    assert ledger.mark_verified("r", [("a@x.test", "new"), ("b@x.test", "h")]) == 2
    states = {(r.recipient, r.sha256): r.state for r in ledger.rows("r")}
    assert states == {
        ("a@x.test", "new"): "verified",
        ("a@x.test", "old"): "rendered",
        ("b@x.test", "h"): "verified",
    }
