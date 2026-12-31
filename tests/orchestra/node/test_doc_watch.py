from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from src.orchestra.core.types import Policy
from src.orchestra.node.doc_watch import MAX_DOC_BYTES, DocWatcher
from src.orchestra.node.models import ServiceInfo
from src.orchestra.node.ports import NodeAuthError


class Rec:
    def __init__(self, services: list[ServiceInfo]) -> None:
        self._services = services
        self.docs: list[tuple[str, str, str]] = []
        self.fail: Exception | None = None

    def services(self) -> list[ServiceInfo]:
        return self._services

    def post_doc(self, service: str, path: str, text: str) -> int:
        if self.fail is not None:
            raise self.fail
        self.docs.append((service, path, text))
        return 1


def svc(name: str, path: Path | None, docs: tuple[str, ...] = ("*.md",)) -> ServiceInfo:
    return ServiceInfo(
        name, "n1", "d", Policy.APPROVED, None if path is None else str(path), docs
    )


def test_posts_only_changed_files(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("one", encoding="utf-8")
    (tmp_path / "other.txt").write_text("nope", encoding="utf-8")
    rec = Rec([svc("a", tmp_path)])
    w = DocWatcher(rec, rec.services)
    assert w.scan() == 1
    assert rec.docs == [("a", "CLAUDE.md", "one")]
    assert w.scan() == 0
    (tmp_path / "CLAUDE.md").write_text("two", encoding="utf-8")
    assert w.scan() == 1
    assert rec.docs[-1] == ("a", "CLAUDE.md", "two")


def test_failed_post_is_retried_next_scan(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    rec = Rec([svc("a", tmp_path)])
    rec.fail = NodeAuthError()
    w = DocWatcher(rec, rec.services)
    with pytest.raises(NodeAuthError):
        w.scan()
    rec.fail = None
    assert w.scan() == 1


def test_skips_big_and_non_utf8(tmp_path: Path) -> None:
    (tmp_path / "big.md").write_bytes(b"a" * (MAX_DOC_BYTES + 1))
    (tmp_path / "bin.md").write_bytes(b"\xff\xfe\x00bad")
    (tmp_path / "ok.md").write_text("tamam çğ", encoding="utf-8")
    rec = Rec([svc("a", tmp_path)])
    DocWatcher(rec, rec.services).scan()
    assert [d[1] for d in rec.docs] == ["ok.md"]


def test_foreign_services_never_read(tmp_path: Path) -> None:
    mine, foreign = tmp_path / "mine", tmp_path / "foreign"
    mine.mkdir()
    foreign.mkdir()
    (mine / "a.md").write_text("m", encoding="utf-8")
    (foreign / "a.md").write_text("f", encoding="utf-8")
    rec = Rec([svc("mine", mine), svc("foreign", None)])
    DocWatcher(rec, rec.services).scan()
    assert rec.docs == [("mine", "a.md", "m")]


def test_globs_nested_and_git_never_read(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text("x", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "y.md").write_text("secret", encoding="utf-8")
    rec = Rec([svc("a", tmp_path, ("docs/**/*.md", "**/*.md", ".git/*.md"))])
    DocWatcher(rec, rec.services).scan()
    assert sorted(d[1] for d in rec.docs) == ["docs/x.md"]


def test_escaping_globs_and_absolute_ignored(tmp_path: Path) -> None:
    svc_dir = tmp_path / "svc"
    svc_dir.mkdir()
    (tmp_path / "outside.md").write_text("o", encoding="utf-8")
    rec = Rec([svc("a", svc_dir, ("../*.md", str(tmp_path / "*.md")))])
    DocWatcher(rec, rec.services).scan()
    assert rec.docs == []


def test_symlink_skipped(tmp_path: Path) -> None:
    svc_dir = tmp_path / "svc"
    svc_dir.mkdir()
    target = tmp_path / "t.md"
    target.write_text("t", encoding="utf-8")
    try:
        os.symlink(target, svc_dir / "link.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    rec = Rec([svc("a", svc_dir)])
    DocWatcher(rec, rec.services).scan()
    assert rec.docs == []


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only")
def test_junction_dir_not_followed(tmp_path: Path) -> None:
    import subprocess

    svc_dir, outside = tmp_path / "svc", tmp_path / "out"
    svc_dir.mkdir()
    outside.mkdir()
    (outside / "z.md").write_text("z", encoding="utf-8")
    r = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(svc_dir / "j"), str(outside)],
        capture_output=True,
    )
    if r.returncode != 0:
        pytest.skip("cannot create a junction")
    rec = Rec([svc("a", svc_dir, ("**/*.md",))])
    DocWatcher(rec, rec.services).scan()
    assert rec.docs == []


def test_sha_uses_utf8_text(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("çğ", encoding="utf-8")
    rec = Rec([svc("a", tmp_path)])
    w = DocWatcher(rec, rec.services)
    w.scan()
    assert w.known[("a", "a.md")] == hashlib.sha256("çğ".encode()).hexdigest()


def test_run_loop_survives_failures_and_stops(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    rec = Rec([svc("a", tmp_path)])
    rec.fail = RuntimeError("boom")
    stop = threading.Event()
    waits: list[float] = []

    def wait(ev: threading.Event, seconds: float) -> bool:
        waits.append(seconds)
        if len(waits) == 2:
            rec.fail = None
        if len(waits) >= 3:
            ev.set()
        return ev.is_set()

    w = DocWatcher(rec, rec.services, interval=7, wait=wait)
    fatal: list[Any] = []
    w.run(stop, on_auth_error=lambda: fatal.append(1))
    assert waits == [7, 7, 7]
    assert [d[1] for d in rec.docs] == ["a.md"]
    assert not fatal


def test_run_reports_auth_error_and_returns(tmp_path: Path) -> None:
    rec = Rec([svc("a", tmp_path)])
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    rec.fail = NodeAuthError()
    fatal: list[int] = []
    DocWatcher(rec, rec.services).run(
        threading.Event(), on_auth_error=lambda: fatal.append(1)
    )
    assert fatal == [1]
