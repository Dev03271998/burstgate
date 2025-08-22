from __future__ import annotations

import pytest
from helpers import W47, write_mini

from burstgate.ledger import Ledger
from burstgate.pipeline import RunConfig, prepare
from burstgate.synth import write_dataset


@pytest.fixture(scope="session")
def chain(tmp_path_factory):
    return write_dataset(tmp_path_factory.mktemp("chain"))


@pytest.fixture(scope="session")
def chain_cfg(chain, tmp_path_factory) -> RunConfig:
    return RunConfig(
        week=W47,
        roster=chain.roster,
        facts=chain.facts,
        stores=chain.stores,
        template=chain.template,
        workdir=tmp_path_factory.mktemp("chain-work"),
    )


@pytest.fixture(scope="session")
def chain_run(chain_cfg):
    """Render and gate the whole chain once: (run_id, inputs, packs, report)."""
    return prepare(chain_cfg)


@pytest.fixture
def mini(tmp_path):
    return write_mini(tmp_path / "mini")


@pytest.fixture
def ledger():
    with Ledger(":memory:") as handle:
        yield handle
