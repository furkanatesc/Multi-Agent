"""Shared builders for the hub API and stream tests."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.hub.api import build_orchestra_router
from src.orchestra.hub.composition import Hub, build_hub
from src.orchestra.hub.settings import HubSettings

TOKEN = "test-operator-token"
OPERATOR = "dr-operator"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PREFIX = "/api/orchestra"

YAML = """\
schema_version: 1
nodes:
  - {name: node-1, os: linux}
services:
  - {name: svc-a, node: node-1, path: /srv/svc-a, policy: automatic}
  - {name: svc-b, node: node-1, path: /srv/svc-b, policy: automatic}
  - {name: svc-c, node: node-1, path: /srv/svc-c, policy: approved}
prices:
  version: "test"
  models:
    m: {input_per_mtok: 3.0, output_per_mtok: 15.0, cache_per_mtok: 0.3}
"""


def hub_settings(tmp_path: Path, **overrides: object) -> HubSettings:
    path = tmp_path / "orchestra.yaml"
    path.write_text(YAML, encoding="utf-8")
    fields: dict[str, object] = {
        "CONFIG_PATH": path,
        "EMBEDDER": "hash",
        "OPERATOR_NAME": OPERATOR,
        "OPERATOR_TOKEN": TOKEN,
        "WS_POLL_SECONDS": 0.05,
    }
    fields.update(overrides)
    return HubSettings(_env_file=None, **fields)  # type: ignore[arg-type]


def make_hub(
    engine: Engine,
    tmp_path: Path,
    clock: FixedClock | None = None,
    *,
    seed: bool = True,
    **overrides: object,
) -> Hub:
    hub = build_hub(hub_settings(tmp_path, **overrides), engine, clock=clock)
    if seed:
        hub.seed()
    return hub


def make_client(hub: Hub) -> TestClient:
    app = FastAPI()
    app.include_router(build_orchestra_router(hub), prefix=PREFIX)
    return TestClient(app)
