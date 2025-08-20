"""SQLite delivery ledger: what was rendered, verified and sent, per run and recipient."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

STATES = ("rendered", "verified", "sent")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    run_id      TEXT NOT NULL,
    recipient   TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('rendered', 'verified', 'sent')),
    message_id  TEXT NOT NULL,
    pack_path   TEXT NOT NULL,
    sent_at     TEXT,
    reconciled  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, recipient, sha256)
)
"""


@dataclass(frozen=True)
class LedgerRow:
    run_id: str
    recipient: str
    sha256: str
    state: str
    message_id: str
    pack_path: str
    sent_at: str | None
    reconciled: bool


class Ledger:
    """State only moves forward: rendered, then verified, then sent."""

    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), isolation_level=None)
        self._conn.execute(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def record_rendered(
        self, run_id: str, recipient: str, sha256: str, message_id: str, pack_path: str
    ) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO deliveries "
            "(run_id, recipient, sha256, state, message_id, pack_path) "
            "VALUES (?, ?, ?, 'rendered', ?, ?)",
            (run_id, recipient, sha256, message_id, pack_path),
        )

    def mark_verified(self, run_id: str, packs: Iterable[tuple[str, str]]) -> int:
        """Promote the given (recipient, sha256) rows of the run to verified, in one transaction.

        Rows of the run that were rendered earlier with another hash (an attempt that failed the
        gate) are left alone: they never passed it.
        """
        pairs = list(packs)
        self._conn.execute("BEGIN")
        try:
            changed = 0
            for recipient, sha256 in pairs:
                cur = self._conn.execute(
                    "UPDATE deliveries SET state = 'verified' WHERE run_id = ? AND recipient = ? "
                    "AND sha256 = ? AND state = 'rendered'",
                    (run_id, recipient, sha256),
                )
                changed += cur.rowcount
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
        return changed

    def mark_sent(
        self, run_id: str, recipient: str, sha256: str, sent_at: str, reconciled: bool = False
    ) -> None:
        self._conn.execute(
            "UPDATE deliveries SET state = 'sent', sent_at = ?, reconciled = ? "
            "WHERE run_id = ? AND recipient = ? AND sha256 = ? AND state = 'verified'",
            (sent_at, int(reconciled), run_id, recipient, sha256),
        )

    def rows(self, run_id: str) -> list[LedgerRow]:
        cur = self._conn.execute(
            "SELECT run_id, recipient, sha256, state, message_id, pack_path, sent_at, reconciled "
            "FROM deliveries WHERE run_id = ? ORDER BY recipient, sha256",
            (run_id,),
        )
        return [LedgerRow(*r[:7], bool(r[7])) for r in cur.fetchall()]

    def sent(self, run_id: str) -> dict[str, LedgerRow]:
        return {r.recipient: r for r in self.rows(run_id) if r.state == "sent"}

    def counts(self, run_id: str) -> dict[str, int]:
        counts = dict.fromkeys(STATES, 0)
        for row in self.rows(run_id):
            counts[row.state] += 1
        return counts
