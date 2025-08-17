"""Effective-dated entitlements: who may see which stores in a given report week.

A roster row grants one scope (a store, a region, or everything) between ``valid_from`` and
``valid_to``, both inclusive; a blank ``valid_to`` means open ended. Scopes are resolved as of the
*end* of the report week. Rows that share an email address are one recipient and get the union
of their scopes.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .data import DataError, Store
from .weeks import IsoWeek

ROSTER_COLUMNS = (
    "person",
    "email",
    "role",
    "scope_type",
    "scope_value",
    "valid_from",
    "valid_to",
)
SCOPE_TYPES = ("store", "region", "all")
# Headline role of a merged recipient is the highest-ranked role among its active rows. A temporary
# acting role never outranks the post the person actually holds.
ROLE_RANK = {
    "executive": 0,
    "regional_manager": 1,
    "store_manager": 2,
    "acting_regional_manager": 3,
}


@dataclass(frozen=True)
class RosterRow:
    person: str
    email: str
    role: str
    scope_type: str
    scope_value: str
    valid_from: date
    valid_to: date | None

    def active_on(self, day: date) -> bool:
        return self.valid_from <= day and (self.valid_to is None or self.valid_to >= day)


@dataclass(frozen=True)
class Recipient:
    email: str
    people: tuple[str, ...]
    roles: tuple[str, ...]
    stores: tuple[str, ...]

    @property
    def primary_role(self) -> str:
        return self.roles[0]


@dataclass(frozen=True)
class EmptyScope:
    email: str
    people: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Resolution:
    week: IsoWeek
    recipients: tuple[Recipient, ...]
    empty: tuple[EmptyScope, ...]


def load_roster(path: Path, stores: dict[str, Store]) -> list[RosterRow]:
    try:
        handle = path.open(newline="", encoding="utf-8")
    except OSError as exc:
        raise DataError([f"cannot read {path.name}: {exc.strerror}"]) from exc
    regions = {s.region for s in stores.values()}
    errors: list[str] = []
    rows: list[RosterRow] = []
    with handle:
        reader = csv.DictReader(handle)
        missing = [c for c in ROSTER_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise DataError([f"{path.name}: missing column(s) {', '.join(missing)}"])
        for raw in reader:
            where = f"{path.name} line {reader.line_num}"
            try:
                rows.append(_parse_row(raw, stores, regions))
            except ValueError as exc:
                errors.append(f"{where}: {exc}")
    if errors:
        raise DataError(errors)
    return rows


def _parse_row(raw: dict[str, str], stores: dict[str, Store], regions: set[str]) -> RosterRow:
    person = raw["person"].strip()
    email = raw["email"].strip().lower()
    if not person or "@" not in email:
        raise ValueError(f"person {person!r} needs a name and a valid email")
    role = raw["role"].strip()
    if role not in ROLE_RANK:
        raise ValueError(f"unknown role {role!r} for {person}")
    scope_type = raw["scope_type"].strip()
    scope_value = raw["scope_value"].strip()
    if scope_type not in SCOPE_TYPES:
        raise ValueError(f"unknown scope type {scope_type!r} for {person}")
    if scope_type == "store" and scope_value not in stores:
        raise ValueError(f"{person} is scoped to unknown store {scope_value!r}")
    if scope_type == "region" and scope_value not in regions:
        raise ValueError(f"{person} is scoped to unknown region {scope_value!r}")
    try:
        valid_from = date.fromisoformat(raw["valid_from"].strip())
        valid_to = date.fromisoformat(raw["valid_to"].strip()) if raw["valid_to"].strip() else None
    except ValueError:
        raise ValueError(f"{person} has an invalid valid_from/valid_to date") from None
    if valid_to is not None and valid_to < valid_from:
        raise ValueError(f"{person} has valid_to before valid_from")
    return RosterRow(person, email, role, scope_type, scope_value, valid_from, valid_to)


def _stores_in_scope(row: RosterRow, open_stores: dict[str, Store]) -> set[str]:
    if row.scope_type == "all":
        return set(open_stores)
    if row.scope_type == "region":
        return {code for code, s in open_stores.items() if s.region == row.scope_value}
    return {row.scope_value} & set(open_stores)


def resolve(rows: list[RosterRow], stores: dict[str, Store], week: IsoWeek) -> Resolution:
    """Resolve every roster email to the stores it may see for ``week``."""
    open_stores = {code: s for code, s in stores.items() if s.open_during(week)}
    by_email: dict[str, list[RosterRow]] = {}
    for row in rows:
        by_email.setdefault(row.email, []).append(row)

    recipients: list[Recipient] = []
    empty: list[EmptyScope] = []
    for email in sorted(by_email):
        group = by_email[email]
        people = tuple(sorted({r.person for r in group}))
        active = [r for r in group if r.active_on(week.end)]
        if not active:
            empty.append(EmptyScope(email, people, f"no scope valid on {week.end.isoformat()}"))
            continue
        granted: set[str] = set()
        for row in active:
            granted |= _stores_in_scope(row, open_stores)
        if not granted:
            empty.append(EmptyScope(email, people, "active scope covers no open store"))
            continue
        roles = tuple(sorted({r.role for r in active}, key=lambda r: ROLE_RANK[r]))
        active_people = tuple(sorted({r.person for r in active}))
        recipients.append(Recipient(email, active_people, roles, tuple(sorted(granted))))
    return Resolution(week, tuple(recipients), tuple(empty))
