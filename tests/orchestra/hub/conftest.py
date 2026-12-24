"""Hub tests never depend on the developer's ORCHESTRA_* environment."""

from __future__ import annotations

import os

import pytest

from src.orchestra.hub.settings import HubSettings

_KEEP = {"ORCHESTRA_TEST_DATABASE_URL"}  # opt-in for the integration DB


@pytest.fixture(autouse=True)
def _clean_orchestra_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith("ORCHESTRA_") and name.upper() not in _KEEP:
            monkeypatch.delenv(name)
    # Nor on a developer .env: HubSettings() reads only what a test sets.
    monkeypatch.setitem(HubSettings.model_config, "env_file", None)
