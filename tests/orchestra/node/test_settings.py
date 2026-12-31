"""NodeSettings: fail closed on a public hub, a short token or a bad parallelism."""

from __future__ import annotations

import ast
import pathlib
from pathlib import Path
from typing import Any

import pytest

from src.orchestra.node.settings import ConfigError, NodeSettings, load_settings

TOKEN = "t" * 32
NODE_DIR = pathlib.Path(__file__).resolve().parents[3] / "src" / "orchestra" / "node"
FORBIDDEN = ("src.orchestra.hub", "src.orchestra.adapters.postgres")


def _settings(**overrides: Any) -> NodeSettings:
    fields: dict[str, Any] = {
        "NAME": "pc-1",
        "HUB_URL": "http://192.168.1.10:8000",
        "TOKEN": TOKEN,
        "WORKTREE_ROOT": Path("C:/orchestra/worktrees"),
        "RUNTIME": "cli",
    }
    fields.update(overrides)
    return NodeSettings(**fields)


def test_defaults_and_private_hub_accepted() -> None:
    s = _settings()
    assert s.MAX_PARALLEL == 2  # a same-node ask can be answered mid-run
    assert s.CLAUDE_PATH == "claude"
    assert s.MODEL == ""
    assert s.MAX_TURNS == 40
    assert s.HUB_URL == "http://192.168.1.10:8000"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000",
        "http://127.0.0.1:8000/",
        "http://127.8.9.1",
        "http://[::1]:8000",
        "https://10.1.2.3",
        "http://172.16.0.5:8000",
        "http://172.31.255.254",
        "http://192.168.0.2",
    ],
)
def test_loopback_and_rfc1918_hubs_accepted(url: str) -> None:
    assert _settings(HUB_URL=url).HUB_URL == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8",
        "http://172.32.0.1",
        "http://169.254.1.1",
        "http://hub.example.com",
        "http://[2001:db8::1]",
        "ftp://192.168.1.10",
        "192.168.1.10:8000",
        "http://user:pw@192.168.1.10",
        "http://192.168.1.10/?q=1",
    ],
)
def test_public_or_malformed_hub_rejected(url: str) -> None:
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_HUB_URL"):
        _settings(HUB_URL=url)


def test_short_token_rejected_without_echoing_it() -> None:
    short = "  " + "s" * 31 + "  "
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_TOKEN") as info:
        _settings(TOKEN=short)
    assert "s" * 31 not in str(info.value)


def test_token_is_stripped_and_secret() -> None:
    s = _settings(TOKEN=f"  {TOKEN}\n")
    assert s.TOKEN.get_secret_value() == TOKEN
    assert TOKEN not in repr(s)


@pytest.mark.parametrize("value", [0, 5, -1])
def test_max_parallel_out_of_range_rejected(value: int) -> None:
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_MAX_PARALLEL"):
        _settings(MAX_PARALLEL=value)


def test_blank_name_rejected() -> None:
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_NAME"):
        _settings(NAME="  ")


def test_load_settings_reads_env_and_names_missing_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("NAME", "HUB_URL", "TOKEN", "WORKTREE_ROOT", "RUNTIME"):
        monkeypatch.delenv(f"ORCHESTRA_NODE_{var}", raising=False)
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_TOKEN"):
        load_settings()
    monkeypatch.setenv("ORCHESTRA_NODE_NAME", "pc-1")
    monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", TOKEN)
    monkeypatch.setenv("ORCHESTRA_NODE_WORKTREE_ROOT", "C:/wt")
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "sdk")
    monkeypatch.setenv("ORCHESTRA_NODE_MAX_PARALLEL", "3")
    s = load_settings()
    assert (s.NAME, s.RUNTIME, s.MAX_PARALLEL) == ("pc-1", "sdk", 3)


def test_load_settings_bad_literal_does_not_echo_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORCHESTRA_NODE_NAME", "pc-1")
    monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", TOKEN)
    monkeypatch.setenv("ORCHESTRA_NODE_WORKTREE_ROOT", "C:/wt")
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "gpt-secret-runtime")
    with pytest.raises(ConfigError, match="ORCHESTRA_NODE_RUNTIME") as info:
        load_settings()
    assert "gpt-secret-runtime" not in str(info.value)
    assert TOKEN not in str(info.value)


def test_node_imports_no_hub() -> None:
    files = list(NODE_DIR.rglob("*.py"))
    assert files, f"no node files under {NODE_DIR}"
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            else:
                continue
            for n in names:
                bad = any(n == m or n.startswith(m + ".") for m in FORBIDDEN)
                assert not bad, f"{f}: imports {n}"
