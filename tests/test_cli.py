from __future__ import annotations

import re
import sqlite3
from contextlib import closing

import pytest
from typer.testing import CliRunner

from burstgate import __version__
from burstgate.cli import app
from burstgate.demo import run_demo

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def text(result) -> str:
    return " ".join(_ANSI.sub("", result.output).split())


@pytest.fixture
def args(mini, tmp_path):
    def build(*extra: str, template: str = "template") -> list[str]:
        return [
            "--week", "2026-W47",
            "--roster", str(mini["roster"]),
            "--facts", str(mini["facts"]),
            "--template", str(mini[template]),
            "--workdir", str(tmp_path / "work"),
            *extra,
        ]  # fmt: skip

    return build


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0 and text(result) == __version__


def test_no_arguments_shows_help():
    result = runner.invoke(app, [])
    assert "run" in text(result) and "verify" in text(result) and "status" in text(result)


def test_verify_clean_exits_0(args):
    result = runner.invoke(app, ["verify", *args()])
    assert result.exit_code == 0
    assert "GATE PASSED: 6 packs re-read, no findings" in text(result)
    assert "6 packs rendered, 0 sent" in text(result)


def test_verify_dirty_template_exits_2_with_leak(args):
    result = runner.invoke(app, ["verify", *args(template="template_dirty")])
    assert result.exit_code == 2
    assert "GATE FAILED" in text(result)
    assert "LEAK sheet 'lookup' (hidden): 6 packs affected" in text(result)


def test_run_sends_then_rerun_sends_nothing_and_status_reports(args, tmp_path):
    out = tmp_path / "out"
    first = runner.invoke(app, ["run", *args("--run-id", "r1", "--transport", f"file:{out}")])
    assert first.exit_code == 0, first.output
    assert "run r1: 6 packs, sent 6, already sent 0, reconciled 0" in text(first)
    assert len(list(out.glob("*.eml"))) == 6

    again = runner.invoke(app, ["run", *args("--run-id", "r1", "--transport", f"file:{out}")])
    assert again.exit_code == 0
    assert "sent 0, already sent 6" in text(again)

    status = runner.invoke(app, ["status", "r1", "--workdir", str(tmp_path / "work")])
    assert status.exit_code == 0
    assert text(status) == "run r1: rendered 0, verified 0, sent 6"


def test_run_with_leak_exits_2_and_sends_nothing(args, tmp_path):
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["run", *args("--transport", f"file:{out}", template="template_dirty")]
    )
    assert result.exit_code == 2
    assert "LEAK sheet 'lookup' (hidden)" in text(result) and "0 sent" in text(result)
    assert list(out.glob("*.eml")) == []


def test_run_with_duplicate_fact_row_exits_1_and_renders_nothing(args, mini, tmp_path):
    lines = mini["facts"].read_text().splitlines()
    mini["facts"].write_text("\n".join([*lines, lines[1]]) + "\n")
    result = runner.invoke(app, ["run", *args("--transport", f"file:{tmp_path / 'out'}")])
    assert result.exit_code == 1
    out = text(result)
    assert "validation failed:" in out and "duplicate fact row for store S-001" in out
    assert "nothing rendered, 0 sent" in out
    with closing(sqlite3.connect(tmp_path / "work" / "ledger.sqlite")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone() == (0,)


def test_bad_week_and_bad_transport_exit_1(args):
    argv = args()
    argv[1] = "2026-47"
    bad_week = runner.invoke(app, ["verify", *argv])
    assert bad_week.exit_code == 1 and text(bad_week).startswith("error:")
    bad_transport = runner.invoke(app, ["run", *args("--transport", "carrier-pigeon")])
    assert bad_transport.exit_code == 1
    assert "unknown transport" in text(bad_transport)


def test_status_errors_exit_1(tmp_path, args):
    missing = runner.invoke(app, ["status", "x", "--workdir", str(tmp_path / "none")])
    assert missing.exit_code == 1 and "no ledger at" in text(missing)
    runner.invoke(app, ["run", *args("--run-id", "r", "--transport", f"file:{tmp_path / 'o'}")])
    unknown = runner.invoke(app, ["status", "nope", "--workdir", str(tmp_path / "work")])
    assert unknown.exit_code == 1
    assert "no deliveries recorded for run nope" in text(unknown)


def test_status_lists_packs_that_are_not_sent(args, tmp_path):
    runner.invoke(app, ["run", *args("--run-id", "r", "--transport", f"file:{tmp_path / 'o'}")])
    with closing(sqlite3.connect(tmp_path / "work" / "ledger.sqlite")) as conn:
        conn.execute("UPDATE deliveries SET state = 'verified' WHERE recipient = 'dan@x.test'")
        conn.commit()
    result = runner.invoke(app, ["status", "r", "--workdir", str(tmp_path / "work")])
    assert "run r: rendered 0, verified 1, sent 5" in text(result)
    assert "verified dan@x.test" in text(result)


def test_demo_narration_and_return_code(tmp_path):
    lines: list[str] = []
    code = run_demo(tmp_path / "demo", lines.append)
    out = "\n".join(lines)
    assert code == 0
    assert "total 131 packs" in " ".join(out.split())
    assert "store_manager 119 packs" in " ".join(out.split())
    assert "no pack for m099@stores.example.com (M-099)" in out
    assert "duplicate fact row for store S-005 week 2026-W47 line item labour" in out
    assert "GATE FAILED: 131 finding(s) across 131 packs" in out
    assert "LEAK sheet 'lookup' (hidden): 131 packs affected" in out
    assert "crash: simulated crash after 57 sends" in out
    assert "ledger after crash: rendered 0, verified 74, sent 57" in out
    assert "skipped 57 already sent, sent 74 remaining" in out
    assert "rerun of the completed run: sent 0, skipped 131" in out
    assert "131 messages, 131 distinct Message-IDs, max 1 per recipient" in out


def test_demo_command_exits_0(tmp_path):
    result = runner.invoke(app, ["demo", "--workdir", str(tmp_path / "d")])
    assert result.exit_code == 0
    assert "131 messages, 131 distinct Message-IDs" in text(result)
