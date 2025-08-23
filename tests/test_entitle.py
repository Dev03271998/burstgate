from __future__ import annotations

from dataclasses import replace

import pytest
from helpers import W46, W47, write_csv

from burstgate.data import DataError, load_stores
from burstgate.entitle import load_roster, resolve
from burstgate.weeks import IsoWeek


def _resolve(paths, week):
    stores = load_stores(paths["stores"])
    return resolve(load_roster(paths["roster"], stores), stores, week)


def test_mini_week_47_exact_recipient_sets(mini):
    res = _resolve(mini, W47)
    got = {r.email: r.stores for r in res.recipients}
    assert got == {
        "alice@x.test": ("S-001",),
        "bob@x.test": ("S-003",),  # moved on Wednesday 18 November
        "carol@x.test": ("S-002",),
        "dan@x.test": ("S-003", "S-004"),  # S-005 is closed
        "erin@x.test": ("S-001", "S-002", "S-006"),  # own store plus acting for R1
        "fran@x.test": ("S-001", "S-002", "S-003", "S-004", "S-006"),
    }
    assert [e.email for e in res.empty] == ["gina@x.test"]


def test_scope_is_resolved_at_week_end_not_week_start(mini):
    stores = load_stores(mini["stores"])
    rows = load_roster(mini["roster"], stores)
    w46 = resolve(rows, stores, W46)
    got = {r.email: r.stores for r in w46.recipients}
    assert got["bob@x.test"] == ("S-002",)
    assert "carol@x.test" not in got  # her scope starts on 18 November
    assert {e.email for e in w46.empty} == {"carol@x.test", "gina@x.test"}


def test_valid_to_is_inclusive(mini, tmp_path):
    path = write_csv(
        tmp_path / "r.csv",
        ["person", "email", "role", "scope_type", "scope_value", "valid_from", "valid_to"],
        [
            ["a", "a@x.test", "store_manager", "store", "S-001", "2025-01-01", "2026-11-22"],
            ["b", "b@x.test", "store_manager", "store", "S-002", "2025-01-01", "2026-11-21"],
        ],
    )
    stores = load_stores(mini["stores"])
    res = resolve(load_roster(path, stores), stores, W47)
    assert [r.email for r in res.recipients] == ["a@x.test"]
    assert res.empty[0].email == "b@x.test"


def test_roles_sharing_an_email_merge_to_one_recipient_with_the_union(mini):
    res = _resolve(mini, W47)
    erin = next(r for r in res.recipients if r.email == "erin@x.test")
    assert erin.roles == ("store_manager", "acting_regional_manager")
    assert erin.primary_role == "store_manager"
    assert erin.people == ("erin",)
    assert len([r for r in res.recipients if r.email == "erin@x.test"]) == 1


def test_email_matching_ignores_case(mini, tmp_path):
    path = write_csv(
        tmp_path / "r.csv",
        ["person", "email", "role", "scope_type", "scope_value", "valid_from", "valid_to"],
        [
            ["a", "Pat@X.test", "store_manager", "store", "S-001", "2025-01-01", ""],
            ["a", "pat@x.test", "store_manager", "store", "S-002", "2025-01-01", ""],
        ],
    )
    stores = load_stores(mini["stores"])
    res = resolve(load_roster(path, stores), stores, W47)
    assert [(r.email, r.stores) for r in res.recipients] == [("pat@x.test", ("S-001", "S-002"))]


def test_scope_on_only_closed_stores_is_empty_with_reason(mini):
    res = _resolve(mini, W47)
    assert res.empty[0].reason == "no scope valid on 2026-11-22"
    stores = load_stores(mini["stores"])
    rows = load_roster(mini["roster"], stores)
    closed_only = [replace(r, valid_to=None) for r in rows if r.person == "gina"]
    res2 = resolve(closed_only, stores, W47)
    assert res2.empty[0].reason == "active scope covers no open store"


@pytest.mark.parametrize(
    ("row", "fragment"),
    [
        (["a", "a@x.test", "boss", "store", "S-001", "2025-01-01", ""], "unknown role"),
        (["a", "a@x.test", "executive", "galaxy", "", "2025-01-01", ""], "unknown scope type"),
        (["a", "a@x.test", "store_manager", "store", "S-777", "2025-01-01", ""], "unknown store"),
        (["a", "a@x.test", "regional_manager", "region", "R9", "2025-01-01", ""], "unknown region"),
        (["a", "nomail", "executive", "all", "", "2025-01-01", ""], "valid email"),
        (["a", "a@x.test", "executive", "all", "", "2026-02-01", "2026-01-01"], "valid_to before"),
        (["a", "a@x.test", "executive", "all", "", "01/02/2026", ""], "invalid valid_from"),
    ],
)
def test_roster_validation(mini, tmp_path, row, fragment):
    path = write_csv(
        tmp_path / "r.csv",
        ["person", "email", "role", "scope_type", "scope_value", "valid_from", "valid_to"],
        [row],
    )
    with pytest.raises(DataError, match=fragment):
        load_roster(path, load_stores(mini["stores"]))


def test_chain_week_47_pack_counts_and_planted_cases(chain):
    stores = load_stores(chain.stores)
    res = resolve(load_roster(chain.roster, stores), stores, W47)
    by_role: dict[str, int] = {}
    for r in res.recipients:
        by_role[r.primary_role] = by_role.get(r.primary_role, 0) + 1
    assert len(res.recipients) == 131
    assert by_role == {"store_manager": 119, "regional_manager": 8, "executive": 4}

    by_email = {r.email: r for r in res.recipients}
    assert by_email["m031@stores.example.com"].stores == ("S-071",)
    assert by_email["m121@stores.example.com"].stores == ("S-044",)
    assert "m071@stores.example.com" not in by_email  # scope ended 17 November
    assert "m099@stores.example.com" not in by_email  # S-099 closed 31 October
    assert "rm3@regions.example.com" not in by_email  # on leave
    assert {e.email for e in res.empty} == {
        "m071@stores.example.com",
        "m099@stores.example.com",
        "rm3@regions.example.com",
    }
    assert all("S-099" not in r.stores for r in res.recipients)

    acting = by_email["m012@stores.example.com"]
    r3_open = {c for c, s in stores.items() if s.region == "R3" and s.open_during(W47)}
    assert set(acting.stores) == r3_open | {"S-012"}
    assert "S-012" in r3_open  # S-012 is itself in R3, so the union equals the region
    assert acting.roles == ("store_manager", "acting_regional_manager")
    assert len(by_email["exec1@hq.example.com"].stores) == 119


def test_chain_move_as_of_week_45_is_the_old_store(chain):
    stores = load_stores(chain.stores)
    rows = load_roster(chain.roster, stores)
    w45 = resolve(rows, stores, IsoWeek(2026, 45))
    mover = next(r for r in w45.recipients if r.email == "m031@stores.example.com")
    assert mover.stores == ("S-044",)
    w47 = resolve(rows, stores, IsoWeek(2026, 47))
    assert next(r for r in w47.recipients if r.email == "m031@stores.example.com").stores == (
        "S-071",
    )
