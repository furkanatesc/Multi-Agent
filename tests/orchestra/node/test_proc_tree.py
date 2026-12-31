"""ProcessTree: the Job Object, and a logged warning when it is unavailable."""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest

from src.orchestra.node import proc_tree
from src.orchestra.node.proc_tree import ProcessTree

win_only = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects")


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, **kw: Any) -> None:
        self.events.append((event, kw))


def _tree() -> ProcessTree:
    return ProcessTree([sys.executable, "-c", "pass"], cwd=os.getcwd(), env=os.environ)


@win_only
def test_job_object_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    log = _Log()
    monkeypatch.setattr(proc_tree, "logger", log)
    tree = _tree()
    try:
        assert tree.has_job
    finally:
        tree.close()
    assert log.events == []


@win_only
@pytest.mark.parametrize(
    ("job", "error"),
    [(lambda _h: None, "JobRefused"), (None, "OSError")],
)
def test_unavailable_job_is_logged_by_class_name(
    monkeypatch: pytest.MonkeyPatch, job: Any, error: str
) -> None:
    def boom(_h: int) -> int | None:
        raise OSError("secret detail")

    log = _Log()
    monkeypatch.setattr(proc_tree, "logger", log)
    monkeypatch.setattr(proc_tree, "_new_job", job if job is not None else boom)
    tree = _tree()
    try:
        assert not tree.has_job
    finally:
        tree.close()
    assert log.events == [("orchestra.job_unavailable", {"error": error})]
