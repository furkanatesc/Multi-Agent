from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.orchestra.node import __main__ as node_main
from src.orchestra.node import runtime_sdk
from src.orchestra.node.gate import Gate, make_gate
from src.orchestra.node.runtime_cli import ClaudeCliRuntime
from src.orchestra.node.runtime_sdk import ClaudeSdkRuntime
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.worktrees import GitWorktrees
from tests.orchestra.node.fakes import make_claim
from tests.orchestra.node.test_tools import T


def settings(tmp: Path, runtime: str) -> NodeSettings:
    return NodeSettings(
        NAME="n1",
        HUB_URL="http://127.0.0.1:8000",
        TOKEN="t" * 40,  # type: ignore[arg-type]
        WORKTREE_ROOT=tmp / "wt",
        RUNTIME=runtime,  # type: ignore[arg-type]
        CLAUDE_PATH=sys.executable,
    )


def test_cli_components(tmp_path: Path) -> None:
    factory, worktrees, gate_factory = node_main.components(
        settings(tmp_path, "cli"),
        T(),  # type: ignore[arg-type]
    )
    rt = factory()
    assert isinstance(rt, ClaudeCliRuntime)
    assert factory() is rt  # one runtime: the help probe stays cached
    assert isinstance(worktrees, GitWorktrees)
    assert gate_factory is make_gate
    gate = gate_factory(T(), make_claim(), tmp_path)  # type: ignore[arg-type]
    assert isinstance(gate, Gate)


def test_sdk_components_need_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="sdk runtime needs ANTHROPIC_API_KEY"):
        node_main.components(settings(tmp_path, "sdk"), T())  # type: ignore[arg-type]


def test_sdk_components(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "k" * 30)
    fake: Any = SimpleNamespace()
    monkeypatch.setattr(runtime_sdk, "_load_sdk", lambda: fake)
    factory, worktrees, _ = node_main.components(
        settings(tmp_path, "sdk"),
        T(),  # type: ignore[arg-type]
    )
    assert isinstance(factory(), ClaudeSdkRuntime)
    assert isinstance(worktrees, GitWorktrees)


def test_main_refuses_to_start_on_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for k in ("NAME", "HUB_URL", "TOKEN", "WORKTREE_ROOT", "RUNTIME", "CLAUDE_PATH"):
        monkeypatch.delenv(f"ORCHESTRA_NODE_{k}", raising=False)
    monkeypatch.setenv("ORCHESTRA_NODE_NAME", "n1")
    monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", "t" * 40)
    monkeypatch.setenv("ORCHESTRA_NODE_WORKTREE_ROOT", str(tmp_path))
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "cli")
    monkeypatch.setenv("ORCHESTRA_NODE_CLAUDE_PATH", str(tmp_path / "no-claude.exe"))
    assert node_main.main() == 2
    err = capsys.readouterr().err
    assert "claude" in err and "t" * 40 not in err
