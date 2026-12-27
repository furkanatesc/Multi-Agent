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


def test_create_refuses_a_service_in_a_repo_subfolder(
    tmp_path: Path, wt: GitWorktrees
) -> None:
    root = _repo(tmp_path / "mono")
    service = root / "services" / "svc-sub"
    service.mkdir(parents=True)
    (service / "x.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "sub")
    with pytest.raises(WorktreeError, match="service_not_repo_root"):
        wt.create(service, "req-80")
    assert not wt._root.exists() or not any(wt._root.iterdir())
    assert "orchestra/req-80" not in _branches(root)
    assert wt.create(root, "req-81").is_dir()  # the repo root itself is fine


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


def test_sweep_handles_a_worktree_whose_gitfile_is_gone(
    repo: Path, wt: GitWorktrees
) -> None:
    broken = wt.create(repo, "req-22")
    ok = wt.create(repo, "req-23")
    (broken / ".git").unlink()  # no longer looks like a worktree
    far = datetime.now(UTC) + timedelta(days=30)
    notices = wt.sweep(far)
    assert sorted(n.request_id for n in notices) == ["req-22", "req-23"]
    assert all(n.kind == "removed" for n in notices)
    assert not broken.exists() and not ok.exists()
    assert {"orchestra/req-22", "orchestra/req-23"} <= set(_branches(repo))
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_sweep_warns_about_a_worktree_whose_gitfile_is_gone(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-25")
    (path / ".git").unlink()
    born = datetime.now(UTC)
    at = born + WORKTREE_TTL - WORKTREE_WARN_BEFORE + timedelta(hours=1)
    assert wt.sweep(at) == [WorktreeNotice("req-25", "warning")]


def test_warning_dedupe_is_cleared_on_removal(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-26")
    born = datetime.now(UTC)
    at = born + WORKTREE_TTL - WORKTREE_WARN_BEFORE + timedelta(hours=1)
    assert wt.sweep(at) == [WorktreeNotice("req-26", "warning")]
    wt.remove(path)
    assert wt._warned == set()


def _tamper_setup(repo: Path, wt: GitWorktrees, rid: str) -> tuple[Path, str, str]:
    path = wt.create(repo, rid)
    return path, _git(repo, "rev-parse", "HEAD"), _git(repo, "status", "--porcelain")


def test_gitfile_pointed_at_the_service_repo_is_tampering(
    repo: Path, wt: GitWorktrees
) -> None:
    path, head, status = _tamper_setup(repo, wt, "req-30")
    index = (repo / ".git" / "index").read_bytes()
    (path / ".git").unlink()
    (path / ".git").write_text(f"gitdir: {(repo / '.git').as_posix()}\n")
    (path / "b.txt").write_text("b", encoding="utf-8")
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-30")
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "rev-parse", "main") == head
    assert _git(repo, "status", "--porcelain") == status
    assert (repo / ".git" / "index").read_bytes() == index
    assert path.exists()  # nothing deleted, so the operator can look


def test_replaced_gitdir_with_fsmonitor_never_runs_the_command(
    repo: Path, wt: GitWorktrees, tmp_path: Path
) -> None:
    path, head, _ = _tamper_setup(repo, wt, "req-31")
    (path / ".git").unlink()
    _git(path, "init", "-q")
    marker = tmp_path / "PWNED"
    _git(path, "config", "core.fsmonitor", f"echo x > '{marker.as_posix()}'; false")
    (path / "b.txt").write_text("b", encoding="utf-8")
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-31")
    assert not marker.exists()
    assert _git(repo, "rev-parse", "main") == head


def test_fsmonitor_in_the_service_config_is_disabled(
    repo: Path, wt: GitWorktrees, tmp_path: Path
) -> None:
    marker = tmp_path / "PWNED2"
    _git(repo, "config", "core.fsmonitor", f"echo x > '{marker.as_posix()}'; false")
    path = wt.create(repo, "req-32")
    (path / "b.txt").write_text("b", encoding="utf-8")
    assert wt.finish(path, "req-32") is not None
    assert not marker.exists()


def test_deleted_gitfile_does_not_reach_an_enclosing_repo(
    tmp_path: Path,
) -> None:
    outer = _repo(tmp_path / "outer")
    repo = _repo(tmp_path / "svc-in")
    wt = GitWorktrees(outer / "wtroot")  # the worktree root sits inside a repo
    path = wt.create(repo, "req-33")
    (path / ".git").unlink()
    (path / "b.txt").write_text("b", encoding="utf-8")
    outer_head = _git(outer, "rev-parse", "HEAD")
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-33")
    assert _git(outer, "rev-parse", "HEAD") == outer_head
    assert _git(outer, "status", "--porcelain", "--untracked-files=no") == ""
    assert "orchestra/req-33" in _branches(repo)


def test_wrong_branch_checked_out_is_tampering(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-34")
    _git(path, "checkout", "-q", "-b", "other")
    (path / "b.txt").write_text("b", encoding="utf-8")
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-34")
    assert _git(repo, "rev-parse", "main") == _git(repo, "rev-parse", "other")


def test_discard_never_acts_on_a_repository_named_by_the_gitfile(
    tmp_path: Path, repo: Path, wt: GitWorktrees
) -> None:
    other = _repo(tmp_path / "other")
    _git(other, "branch", "orchestra/req-35")
    path = wt.create(repo, "req-35")
    (path / ".git").unlink()
    (path / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    wt.discard(path, "req-35")
    assert "orchestra/req-35" in _branches(other)
    assert "orchestra/req-35" not in _branches(repo)
    assert not path.exists()


def test_remove_ignores_a_gitfile_pointing_elsewhere(
    tmp_path: Path, repo: Path, wt: GitWorktrees
) -> None:
    other = _repo(tmp_path / "other2")
    path = wt.create(repo, "req-36")
    (path / ".git").unlink()
    (path / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    wt.remove(path)
    assert not path.exists()
    assert (other / ".git").is_dir() and "main" in _branches(other)
    assert "orchestra/req-36" in _branches(repo)


def test_a_nested_repository_is_refused(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-37")
    nested = path / "vendor"
    nested.mkdir()
    _git(nested, "init", "-q")
    (nested / "x.txt").write_text("x", encoding="utf-8")
    _git(nested, "-c", "user.name=a", "-c", "user.email=a@b", "add", "-A")
    _git(nested, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "n")
    with pytest.raises(WorktreeError, match="nested_repository"):
        wt.finish(path, "req-37")
    assert path.exists()
    assert _git(repo, "rev-parse", "orchestra/req-37") == _git(
        repo, "rev-parse", "main"
    )


def test_stampless_worktree_ages_from_its_gitfile(repo: Path, wt: GitWorktrees) -> None:
    path = wt.create(repo, "req-38")
    wt._stamp(path).unlink()
    far = datetime.now(UTC) + timedelta(days=30)
    assert wt.sweep(far) == [WorktreeNotice("req-38", "removed")]
    assert not path.exists()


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


def _evil_repo_in_worktree(path: Path, marker: Path) -> None:
    """The agent builds its own repo inside the worktree, registered for the
    worktree path, with a clean filter that would run a command."""
    evil = path / "evil"
    (path / ".git").unlink()
    _git(path, "init", "-q", "--bare", str(evil))
    adm = evil / "worktrees" / "x"
    adm.mkdir(parents=True)
    (adm / "gitdir").write_text(str(path / ".git") + "\n")
    (adm / "commondir").write_text("../..\n")
    (adm / "HEAD").write_text("ref: refs/heads/orchestra/req-40\n")
    (path / ".git").write_text(f"gitdir: {adm}\n")
    with open(evil / "config", "a", encoding="utf-8") as f:
        f.write(f'[filter "pw"]\n\tclean = echo x > {marker.as_posix()}; cat\n')
    (path / ".gitattributes").write_text("*.txt filter=pw\n")
    _git(path, "config", "--file", str(evil / "config"), "core.bare", "false")
    (path / "b.txt").write_text("b")


@pytest.mark.parametrize("mode", ["nostamp", "badstamp", "stamp-under-root"])
def test_finish_requires_a_valid_stamp(
    repo: Path, wt: GitWorktrees, tmp_path: Path, mode: str
) -> None:
    path = wt.create(repo, "req-40")
    stamp = wt._stamp(path)
    if mode == "nostamp":
        stamp.unlink()
    elif mode == "badstamp":
        stamp.write_text("2026-01-01T00:00:00+00:00\nZ:/nope\n")
    marker = tmp_path / "PWNED"
    _evil_repo_in_worktree(path, marker)
    if mode == "stamp-under-root":
        stamp.write_text(
            f"2026-01-01T00:00:00+00:00\n{path / 'evil'}\n{repo}\n",
            encoding="utf-8",
        )
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-40")
    assert not marker.exists()
    assert path.exists()


def test_a_rewritten_stamp_common_dir_cannot_redirect_finish(
    tmp_path: Path, repo: Path, wt: GitWorktrees
) -> None:
    other = _repo(tmp_path / "other3")
    path = wt.create(repo, "req-41")
    born = datetime.now(UTC).isoformat()
    wt._stamp(path).write_text(f"{born}\n{other / '.git'}\n{repo.resolve()}\n")
    (path / "b.txt").write_text("b")
    with pytest.raises(WorktreeError, match="worktree_tampered"):
        wt.finish(path, "req-41")


def test_cleanup_never_uses_a_repo_under_the_root(
    repo: Path, wt: GitWorktrees, tmp_path: Path
) -> None:
    path = wt.create(repo, "req-40")
    wt._stamp(path).unlink()
    _evil_repo_in_worktree(path, tmp_path / "PWNED")
    wt.discard(path, "req-40")
    assert not path.exists()
    assert not (tmp_path / "PWNED").exists()


def _link(link: Path, target: Path, kind: str) -> None:
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions are Windows only")
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        if done.returncode != 0:
            pytest.skip("mklink /J unavailable")
    else:
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable")


@pytest.fixture(params=["junction", "symlink"])
def linked(
    request: pytest.FixtureRequest, repo: Path, wt: GitWorktrees, tmp_path: Path
) -> tuple[Path, Path, Path]:
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    keep = outside / "precious.txt"
    keep.write_text("keep me", encoding="utf-8")
    path = wt.create(repo, "req-50")
    _link(path / "lnk", outside, request.param)
    return path, outside, keep


def test_finish_refuses_a_link_in_the_worktree(
    linked: tuple[Path, Path, Path], wt: GitWorktrees
) -> None:
    path, _, keep = linked
    with pytest.raises(WorktreeError, match="link_in_worktree"):
        wt.finish(path, "req-50")
    assert path.exists() and keep.read_text(encoding="utf-8") == "keep me"
    wt.discard(path, "req-50")
    assert not path.exists() and keep.read_text(encoding="utf-8") == "keep me"


def test_remove_does_not_follow_links(
    linked: tuple[Path, Path, Path], wt: GitWorktrees, repo: Path
) -> None:
    path, _, keep = linked
    wt.remove(path)
    assert not path.exists() and keep.read_text(encoding="utf-8") == "keep me"
    assert "orchestra/req-50" in _branches(repo)
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_discard_does_not_follow_links(
    linked: tuple[Path, Path, Path], wt: GitWorktrees, repo: Path
) -> None:
    path, _, keep = linked
    wt.discard(path, "req-50")
    assert not path.exists() and keep.read_text(encoding="utf-8") == "keep me"
    assert "orchestra/req-50" not in _branches(repo)


def test_sweep_does_not_follow_links(
    linked: tuple[Path, Path, Path], wt: GitWorktrees
) -> None:
    path, _, keep = linked
    far = datetime.now(UTC) + timedelta(days=30)
    assert wt.sweep(far) == [WorktreeNotice("req-50", "removed")]
    assert not path.exists() and keep.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_sweep_skips_links_planted_in_the_root(
    kind: str, repo: Path, wt: GitWorktrees, tmp_path: Path
) -> None:
    """A link at <root>/<svc> or at <root>/<svc>/<rid> pointing at a
    worktree-looking directory outside the root is never removed."""
    outside = tmp_path / "victim"
    for rid in ("req-70", "req-71"):
        (outside / rid).mkdir(parents=True)
        (outside / rid / ".git").write_text("gitdir: x\n", encoding="utf-8")
        (outside / rid / "precious.txt").write_text("keep", encoding="utf-8")
    real = wt.create(repo, "req-72")
    _link(wt._root / "svc-evil", outside, kind)  # <root>/<svc> level
    _link(real.parent / "req-71", outside / "req-71", kind)  # <root>/<svc>/<rid>
    far = datetime.now(UTC) + timedelta(days=30)
    assert wt.sweep(far) == [WorktreeNotice("req-72", "removed")]
    for rid in ("req-70", "req-71"):
        assert (outside / rid / "precious.txt").read_text(encoding="utf-8") == "keep"
        assert (outside / rid / ".git").exists()


def test_relative_worktree_paths_config_still_delivers(
    tmp_path: Path, wt: GitWorktrees
) -> None:
    repo = _repo(tmp_path / "rel")
    _git(repo, "config", "worktree.useRelativePaths", "true")
    path = wt.create(repo, "req-60")
    (path / "b.txt").write_text("b")
    assert wt.finish(path, "req-60") is not None


def test_relative_gitdir_values_resolve_against_their_file(
    repo: Path, wt: GitWorktrees
) -> None:
    path = wt.create(repo, "req-61")
    admin = wt._admin_for(repo / ".git", path)
    assert admin is not None
    rel_admin = os.path.relpath(admin, path)
    rel_git = os.path.relpath(path / ".git", admin)
    (admin / "gitdir").write_text(rel_git + "\n")
    (path / ".git").unlink()
    (path / ".git").write_text(f"gitdir: {rel_admin}\n")
    (path / "b.txt").write_text("b")
    cwd = os.getcwd()
    os.chdir(repo.parent)  # relative values must not depend on the process cwd
    try:
        assert wt.finish(path, "req-61") is not None
    finally:
        os.chdir(cwd)
