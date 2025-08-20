"""Where messages go: a fake for tests, .eml files for the demo and CLI, SMTP for real use."""

from __future__ import annotations

import hashlib
import os
import re
import smtplib
from dataclasses import dataclass
from email import message_from_binary_file, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol


class CrashError(RuntimeError):
    """Simulated process death in the middle of a send phase."""


class Transport(Protocol):
    def send(self, message: EmailMessage) -> None: ...

    def sent_message_ids(self) -> set[str]:
        """Message-IDs the transport itself says it accepted (its sent log)."""
        ...


class FakeTransport:
    """Records messages in memory and can die after ``crash_after`` successful sends.

    ``crash_mode="before"`` dies before the next message is accepted. ``"after"`` accepts it and
    then dies before the caller can record it: the "sent but not recorded" window.
    """

    def __init__(self, crash_after: int | None = None, crash_mode: str = "before"):
        if crash_mode not in ("before", "after"):
            raise ValueError("crash_mode must be 'before' or 'after'")
        self.messages: list[EmailMessage] = []
        self.crash_after = crash_after
        self.crash_mode = crash_mode

    def disarm(self) -> None:
        self.crash_after = None

    def send(self, message: EmailMessage) -> None:
        if self.crash_after is not None and len(self.messages) >= self.crash_after:
            if self.crash_mode == "after":
                self.messages.append(message)
            raise CrashError(f"simulated crash after {self.crash_after} sends")
        self.messages.append(message)

    def sent_message_ids(self) -> set[str]:
        return {m["Message-ID"] for m in self.messages}


def _slug(email: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", email.lower()).strip("_")


class FileTransport:
    """Writes one .eml per recipient and run. The directory is its own sent log.

    The file name carries the run id (which names the week), so one directory can hold every
    week's delivery record without a later run overwriting an earlier one.
    """

    def __init__(self, directory: Path | str):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def send(self, message: EmailMessage) -> None:
        run = str(message["X-Burstgate-Run"] or message["Message-ID"] or "")
        tag = f"{_slug(run)[:40]}-{hashlib.sha256(run.encode()).hexdigest()[:8]}"
        target = self.directory / f"{_slug(message['To'])}.{tag}.eml"
        partial = target.with_suffix(".eml.part")
        partial.write_bytes(message.as_bytes())
        partial.replace(target)

    def sent_message_ids(self) -> set[str]:
        ids: set[str] = set()
        for path in sorted(self.directory.glob("*.eml")):
            with path.open("rb") as handle:
                parsed = message_from_binary_file(handle, policy=policy.default)
            if parsed["Message-ID"]:
                ids.add(str(parsed["Message-ID"]))
        return ids


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    user: str | None
    password: str | None
    starttls: bool
    sent_log: Path

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SmtpConfig:
        env = dict(os.environ) if env is None else env
        host = env.get("BURSTGATE_SMTP_HOST")
        if not host:
            raise ValueError("BURSTGATE_SMTP_HOST is not set")
        return cls(
            host=host,
            port=int(env.get("BURSTGATE_SMTP_PORT", "587")),
            user=env.get("BURSTGATE_SMTP_USER"),
            password=env.get("BURSTGATE_SMTP_PASSWORD"),
            starttls=env.get("BURSTGATE_SMTP_STARTTLS", "1") != "0",
            sent_log=Path(env.get("BURSTGATE_SMTP_SENT_LOG", "burstgate-smtp-sent.log")),
        )


class SmtpTransport:
    """Real delivery. SMTP has no sent log to query, so each accepted Message-ID is appended to a
    local file straight after the server accepts it; that file is what resume reconciles against.

    Limit: the append happens after the server accepts, so a crash between the two leaves a
    message that was delivered but is in neither the log nor the ledger, and a resume sends it
    again. Reconciliation is exact for FakeTransport and FileTransport, not for smtp."""

    def __init__(self, config: SmtpConfig):
        self.config = config

    def send(self, message: EmailMessage) -> None:
        cfg = self.config
        with smtplib.SMTP(cfg.host, cfg.port, timeout=30) as client:
            if cfg.starttls:
                client.starttls()
            if cfg.user:
                client.login(cfg.user, cfg.password or "")
            client.send_message(message)
        with cfg.sent_log.open("a", encoding="utf-8") as log:
            log.write(f"{message['Message-ID']}\n")
            log.flush()
            os.fsync(log.fileno())

    def sent_message_ids(self) -> set[str]:
        if not self.config.sent_log.exists():
            return set()
        return {ln.strip() for ln in self.config.sent_log.read_text().splitlines() if ln.strip()}


def from_spec(spec: str) -> Transport:
    """``file:DIR`` or ``smtp``."""
    if spec.startswith("file:") and len(spec) > 5:
        return FileTransport(spec[5:])
    if spec == "smtp":
        return SmtpTransport(SmtpConfig.from_env())
    raise ValueError(f"unknown transport {spec!r}; use file:DIR or smtp")
