"""GitWorktrees against a real git in tmp_path (skipped when git is missing).

Identity is set only inside the test repos; the global git config is never
touched (HOME / XDG / system config are isolated for the whole module)."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.orchestra.core.types import WORKTREE_TTL, WORKTREE_WARN_BEFORE
from src.orchestra.node.ports import Delivery, WorktreeNotice
from src.orchestra.node.worktrees import GitWorktrees, WorktreeError

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git missing")

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolated_git_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig-none"))


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, check=check, timeout=60
    )
    return done.stdout.decode("utf-8", errors="replace").strip()


def _repo(path: Path, identity: bool = True) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    if identity:
        _git(path, "config", "user.name", "Test Dev")
        _git(path, "config", "user.email", "dev@example.test")
    _git(path, "config", "core.autocrlf", "false")
    (path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    _git(
        path,
        "-c",
        "user.name=Seed",
        "-c",
        "user.email=seed@example.test",
        "add",
        "-A",
    )
    _git(
        path,
        "-c",
        "user.name=Seed",
        "-c",
        "user.email=seed@example.test",
        "commit",
        "-q",
        "-m",
        "seed",
    )
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "svc-app")


@pytest.fixture
def wt(tmp_path: Path) -> GitWorktrees:
    return GitWorktrees(tmp_path / "wt")


def _branches(repo: Path) -> list[str]:
    return _git(repo, "branch", "--format=%(refname:short)").split()


def test_create_leaves_the_working_copy_untouched(repo: Path, wt: GitWorktrees) -> None:
    (repo / "wip.txt").write_text("uncommitted\n", encoding="utf-8")
    (repo / "app.py").write_text("print('edited')\n", encoding="utf-8")
    before = _git(repo, "status", "--porcelain")
    head = _git(repo, "rev-parse", "HEAD")

    path = wt.create(repo, "req-1")
    assert path.is_dir() and path.name == "req-1"
    assert path.parent.parent == (wt._root)  # <root>/<service>/<request_id>
    assert _git(path, "rev-parse", "--abbrev-ref", "HEAD") == "orchestra/req-1"
    (path / "app.py").write_text("print('in worktree')\n", encoding="utf-8")
    (path / "new.txt").write_text("n\n", encoding="utf-8")
    delivery = wt.finish(path, "req-1")

    assert delivery is not None
    assert _git(repo, "status", "--porcelain") == before
    assert _git(repo, "rev-parse", "HEAD") == head
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('edited')\n"
    assert (repo / "wip.txt").read_text(encoding="utf-8") == "uncommitted\n"
    assert not (repo / "new.txt").exists()


def test_finish_commits_and_returns_ref_and_diffstat(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-2")
    (path / "feature.py").write_text("x = 1\n", encoding="utf-8")
    delivery = wt.finish(path, "req-2")

    assert isinstance(delivery, Delivery)
    sha = _git(repo, "rev-parse", "orchestra/req-2")
    assert delivery.ref == f"orchestra/req-2@{sha[:7]}"
    assert "feature.py" in delivery.diffstat
    assert _git(repo, "log", "-1", "--format=%s", "orchestra/req-2") == (
        "orchestra: req-2"
    )
    # The stamp file is not part of the commit.
    files = _git(repo, "show", "--name-only", "--format=", "orchestra/req-2")
    assert files.split() == ["feature.py"]
    assert not any(".orchestra" in f for f in files.split())


def test_finish_without_changes_returns_none_and_cleans_up(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-3")
    assert wt.finish(path, "req-3") is None
    assert not path.exists()
    assert "orchestra/req-3" not in _branches(repo)
    # The request id can come back.
    assert wt.create(repo, "req-3").is_dir()


def test_create_refuses_an_existing_directory_or_branch(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-4")
    with pytest.raises(WorktreeError, match="exists"):
        wt.create(repo, "req-4")
    wt.remove(path)  # branch is kept
    assert "orchestra/req-4" in _branches(repo)
    with pytest.raises(WorktreeError, match="exists"):
        wt.create(repo, "req-4")
    _git(repo, "branch", "orchestra/req-5")
    with pytest.raises(WorktreeError, match="exists"):
        wt.create(repo, "req-5")


def test_find_returns_the_existing_worktree_or_none(
    repo: Path, wt: GitWorktrees
) -> None:
    assert wt.find(repo, "req-6") is None
    path = wt.create(repo, "req-6")
    assert wt.find(repo, "req-6") == path
    wt.remove(path)
    assert wt.find(repo, "req-6") is None


def test_remove_keeps_the_branch(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-7")
    wt.remove(path)
    assert not path.exists()
    assert "orchestra/req-7" in _branches(repo)
    wt.remove(path)  # already gone: not an error


def test_remove_deletes_a_dirty_worktree(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-8")
    (path / "junk.txt").write_text("x", encoding="utf-8")
    wt.remove(path)
    assert not path.exists()


def test_discard_removes_directory_and_branch_and_is_idempotent(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-9")
    (path / "half.txt").write_text("half done\n", encoding="utf-8")
    wt.discard(path, "req-9")
    assert not path.exists()
    assert "orchestra/req-9" not in _branches(repo)
    wt.discard(path, "req-9")  # nothing left: still fine
    assert wt.create(repo, "req-9").is_dir()


def test_discard_with_missing_worktree_still_deletes_the_branch(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-10")
    shutil.rmtree(path)  # directory vanished, branch and registration remain
    wt.discard(path, "req-10")
    assert "orchestra/req-10" not in _branches(repo)


def test_discard_with_missing_branch_is_fine(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-11")
    wt.remove(path)
    _git(repo, "branch", "-D", "orchestra/req-11")
    wt.discard(path, "req-11")


def test_discard_never_touches_other_branches(repo: Path, wt: GitWorktrees) -> None:
    keep = wt.create(repo, "keep-me")
    _git(repo, "branch", "feature/mine")
    path = wt.create(repo, "req-12")
    wt.discard(path, "req-12")
    branches = _branches(repo)
    assert {"main", "feature/mine", "orchestra/keep-me"} <= set(branches)
    assert keep.is_dir()
    # A path that is not this request's worktree is refused.
    with pytest.raises(WorktreeError):
        wt.discard(keep, "req-12")
    with pytest.raises(WorktreeError):
        wt.discard(keep, "main")
    assert "orchestra/keep-me" in _branches(repo) and keep.is_dir()


@pytest.mark.parametrize(
    "bad",
    ["", ".hidden", "a/b", "a\\b", "..", "x..y", "a b", "ünï", "-rf", "a.lock",
     "a" * 101, "a;b", "a\nb"],
)  # fmt: skip
def test_untrusted_request_ids_are_refused_before_any_git_call(
    repo: Path, wt: GitWorktrees, bad: str
) -> None:
    with pytest.raises(WorktreeError, match="bad_request_id"):
        wt.create(repo, bad)
    with pytest.raises(WorktreeError, match="bad_request_id"):
        wt.find(repo, bad)
    with pytest.raises(WorktreeError, match="bad_request_id"):
        wt.discard(repo, bad)
    assert _branches(repo) == ["main"]
    assert not wt._root.exists() or not any(wt._root.iterdir())


def test_a_nonexistent_git_binary_is_a_worktree_error(
    repo: Path, tmp_path: Path
) -> None:
    broken = GitWorktrees(tmp_path / "wt", git="definitely-not-git-xyz")
    with pytest.raises(WorktreeError):
        broken.create(repo, "req-13")


def test_turkish_file_name_round_trips(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-14")
    (path / "değişiklik.txt").write_text("güncel\n", encoding="utf-8")
    delivery = wt.finish(path, "req-14")
    assert delivery is not None
    assert "değişiklik.txt" in delivery.diffstat
    assert "\\" not in delivery.diffstat  # no octal-escaped quoting


def test_commit_identity_falls_back_when_none_configured(
    tmp_path: Path, wt: GitWorktrees
) -> None:
    repo = _repo(tmp_path / "noid", identity=False)
    path = wt.create(repo, "req-15")
    (path / "a.txt").write_text("a", encoding="utf-8")
    assert wt.finish(path, "req-15") is not None
    who = _git(repo, "log", "-1", "--format=%an <%ae>", "orchestra/req-15")
    assert who == "Orchestra Node <orchestra@localhost>"


def test_configured_identity_is_used(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-16")
    (path / "a.txt").write_text("a", encoding="utf-8")
    assert wt.finish(path, "req-16") is not None
    who = _git(repo, "log", "-1", "--format=%an <%ae>", "orchestra/req-16")
    assert who == "Test Dev <dev@example.test>"


def test_repository_hooks_do_not_run_on_the_node_commit(
    repo: Path, wt: GitWorktrees, tmp_path: Path
) -> None:
    marker = tmp_path / "hook-ran"
    hooks = repo / ".git" / "hooks"
    for name in ("pre-commit", "commit-msg", "post-commit"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\necho x > '{marker.as_posix()}'\nexit 1\n")
        hook.chmod(0o755)
    path = wt.create(repo, "req-17")
    (path / "a.txt").write_text("a", encoding="utf-8")
    assert wt.finish(path, "req-17") is not None
    assert not marker.exists()


def test_git_failure_message_carries_no_stderr(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-18")
    (path / "SECRET-FILE-NAME.txt").write_text("a", encoding="utf-8")
    shutil.rmtree(path / ".git", ignore_errors=True)
    try:
        (path / ".git").unlink()
    except OSError:
        pass
    with pytest.raises(WorktreeError) as info:
        wt.finish(path, "req-18")
    assert "SECRET" not in str(info.value) and str(repo.name) not in str(info.value)


def test_sweep_warns_once_then_removes_keeping_the_branch(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-19")
    born = datetime.now(UTC)
    assert wt.sweep(born + timedelta(days=1)) == []

    warn_at = born + WORKTREE_TTL - WORKTREE_WARN_BEFORE + timedelta(hours=1)
    assert wt.sweep(warn_at) == [WorktreeNotice("req-19", "warning")]
    assert wt.sweep(warn_at + timedelta(hours=1)) == []  # once per process
    assert path.is_dir()

    gone = wt.sweep(born + WORKTREE_TTL + timedelta(hours=1))
    assert gone == [WorktreeNotice("req-19", "removed")]
    assert not path.exists()
    assert "orchestra/req-19" in _branches(repo)
    assert wt.sweep(born + WORKTREE_TTL + timedelta(days=5)) == []


def test_sweep_removes_without_a_prior_warning_and_ignores_strangers(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-20")
    stray = wt._root / "svc-app" / "not-a-worktree"
    stray.mkdir()
    (wt._root / "loose-file").write_text("x", encoding="utf-8")
    far = datetime.now(UTC) + timedelta(days=30)
    assert wt.sweep(far) == [WorktreeNotice("req-20", "removed")]
    assert not path.exists() and stray.is_dir()


def test_a_fresh_instance_still_sweeps_old_worktrees(
    repo: Path, wt: GitWorktrees
) -> None:
    wt.create(repo, "req-21")
    again = GitWorktrees(wt._root)
    far = datetime.now(UTC) + timedelta(days=30)
    assert again.sweep(far) == [WorktreeNotice("req-21", "removed")]


def test_sweep_survives_a_worktree_it_cannot_remove(
    repo: Path, wt: GitWorktrees
) -> None:
    broken = wt.create(repo, "req-22")
    ok = wt.create(repo, "req-23")
    (broken / ".git").unlink()  # no longer a worktree
    far = datetime.now(UTC) + timedelta(days=30)
    notices = wt.sweep(far)
    assert WorktreeNotice("req-23", "removed") in notices
    assert not ok.exists()


def test_env_disables_git_prompts(
    repo: Path, wt: GitWorktrees, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}
    real = subprocess.run

    def spy(*a: object, **kw: object) -> subprocess.CompletedProcess[bytes]:
        env = kw.get("env")
        assert isinstance(env, dict)
        seen.update(env)
        assert kw.get("shell") is not True and kw.get("timeout") == 60
        return real(*a, **kw)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(subprocess, "run", spy)
    wt.create(repo, "req-24")
    assert seen["GIT_TERMINAL_PROMPT"] == "0"
    assert os.environ.get("GIT_TERMINAL_PROMPT") != "1"
