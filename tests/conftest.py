from __future__ import annotations

from pathlib import Path

import pytest

from mcx import config as cfg
from mcx.paths import Paths
from mcx.service import Service
from tests.fakes import FakeModel, FakeRadio


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    p = Paths(tmp_path / "config", tmp_path / "data", tmp_path / "state")
    p.ensure()
    return p


@pytest.fixture
def radio() -> FakeRadio:
    return FakeRadio()


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
async def service(paths: Paths, radio: FakeRadio, model: FakeModel) -> Service:
    svc = Service(cfg.Config().validate(), paths, radio, model)
    await svc._connect()
    return svc
