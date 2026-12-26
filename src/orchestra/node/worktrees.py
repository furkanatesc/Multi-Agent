"""Git worktrees for change runs (the node's ``Worktrees`` port).

Layout: ``<root>/<service>/<request_id>`` on branch ``orchestra/<request_id>``,
created from the service's current ``HEAD``. The service's own working copy
(uncommitted changes included) is never touched.

- **Birth stamp.** ``create`` writes ``<root>/<service>/.orchestra-created/
  <request_id>`` (outside the worktree, so ``git add -A`` can never commit it
  and no exclude rule in the service's repository is needed). It holds the ISO
  UTC creation time and the repository's git directory, so ``discard`` can
  still delete the branch after the directory is gone and ``sweep`` can age
  worktrees across restarts. A worktree without a readable stamp ages from its
  directory's mtime.
- **Sweep.** Worktrees older than ``WORKTREE_TTL`` are removed (branch kept)
  and reported as ``removed``; those within ``WORKTREE_WARN_BEFORE`` of expiry
  are reported once as ``warning``. The "once" is per process: a set of
  worktree paths already warned; a restart may repeat a warning (harmless).
- **Safety.** Request ids are untrusted: a strict pattern is enforced before
  any git call or path join. A path handed to ``finish``/``remove``/
  ``discard`` must be exactly ``<root>/<service>/<request_id>``, and
  ``discard`` deletes only the branch ``orchestra/<request_id>``.
- **Git calls.** List argv, never a shell, 60 s timeout, no prompts, repository
  hooks disabled (``core.hooksPath`` pointing at a directory that does not
  exist, plus ``--no-verify``), no signing. Errors become
  :class:`WorktreeError` with a short code; git's stderr (which may carry file
  names or contents) is never kept or logged, only the subcommand and the
  return code.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.core.logging import logger
from src.orchestra.core.types import WORKTREE_TTL, WORKTREE_WARN_BEFORE
from src.orchestra.node.ports import Delivery, WorktreeNotice

GIT_TIMEOUT = 60
STAMP_DIR = ".orchestra-created"
BRANCH_PREFIX = "orchestra/"
FALLBACK_NAME = "Orchestra Node"
FALLBACK_EMAIL = "orchestra@localhost"
_REQUEST_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")


class WorktreeError(Exception):
    """A worktree operation failed. The message is a short code."""


def _valid_request_id(request_id: str) -> str:
    if (
        _REQUEST_ID.fullmatch(request_id) is None
        or ".." in request_id
        or request_id.endswith((".", ".lock"))
    ):
        raise WorktreeError("bad_request_id")
    return request_id


def _service_dir_name(service_path: Path) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", service_path.resolve().name)
    return name.lstrip(".")[:40] or "svc"


class GitWorktrees:
    def __init__(
        self,
        root: Path,
        git: str = "git",
        *,
        ttl: timedelta = WORKTREE_TTL,
        warn_before: timedelta = WORKTREE_WARN_BEFORE,
    ) -> None:
        self._root = root
        self._git = git
        self._ttl = ttl
        self._warn_before = warn_before
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    # -- git plumbing ------------------------------------------------------------

    def _run(
        self,
        sub: str,
        *args: str,
        cwd: Path | None = None,
        git_dir: Path | None = None,
        config: tuple[str, ...] = (),
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        argv = [
            self._git,
            "-c",
            f"core.hooksPath={self._root / '.no-hooks'}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.quotepath=false",
        ]
        for item in config:
            argv += ["-c", item]
        if cwd is not None:
            argv += ["-C", str(cwd)]
        if git_dir is not None:
            argv += ["--git-dir", str(git_dir)]
        argv += [sub, *args]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            return subprocess.run(
                argv, check=check, capture_output=True, timeout=GIT_TIMEOUT, env=env
            )
        except subprocess.CalledProcessError as exc:
            logger.warning(
                "orchestra.worktree_git_failed", sub=sub, returncode=exc.returncode
            )
            raise WorktreeError(f"git_{sub}_failed") from None
        except subprocess.TimeoutExpired:
            logger.warning("orchestra.worktree_git_timeout", sub=sub)
            raise WorktreeError(f"git_{sub}_timeout") from None
        except OSError as exc:
            logger.warning(
                "orchestra.worktree_git_unavailable",
                sub=sub,
                error=type(exc).__name__,
            )
            raise WorktreeError("git_unavailable") from None

    @staticmethod
    def _text(done: subprocess.CompletedProcess[bytes]) -> str:
        return done.stdout.decode("utf-8", errors="replace").strip()

    def _common_dir(self, path: Path) -> Path | None:
        """The repository git directory of the worktree at `path`."""
        try:
            done = self._run(
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
                cwd=path,
                check=False,
            )
        except WorktreeError:
            return None
        out = self._text(done)
        return Path(out) if done.returncode == 0 and out else None

    def _branch_exists(self, git_dir: Path, request_id: str) -> bool:
        done = self._run(
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/heads/{BRANCH_PREFIX}{request_id}",
            git_dir=git_dir,
            check=False,
        )
        return done.returncode == 0

    # -- layout and stamps -------------------------------------------------------

    def _target(self, service_path: Path, request_id: str) -> Path:
        return self._root / _service_dir_name(service_path) / request_id

    def _checked(self, path: Path, request_id: str) -> Path:
        """`path` if it is exactly ``<root>/<service>/<request_id>``."""
        resolved = path.resolve()
        if (
            resolved.name != request_id
            or resolved.parent.parent != self._root.resolve()
            or resolved.parent.name.startswith(".")
        ):
            raise WorktreeError("bad_path")
        return resolved

    @staticmethod
    def _stamp(path: Path) -> Path:
        return path.parent / STAMP_DIR / path.name

    def _write_stamp(self, path: Path, git_dir: Path) -> None:
        stamp = self._stamp(path)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(
            f"{datetime.now(UTC).isoformat()}\n{git_dir}\n", encoding="utf-8"
        )

    def _read_stamp(self, path: Path) -> tuple[datetime | None, Path | None]:
        try:
            lines = self._stamp(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            return None, None
        born: datetime | None = None
        try:
            parsed = datetime.fromisoformat(lines[0])
            born = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (IndexError, ValueError):
            pass
        git_dir = Path(lines[1]) if len(lines) > 1 and lines[1] else None
        return born, git_dir

    # -- the port ------------------------------------------------------------------

    def create(self, service_path: Path, request_id: str) -> Path:
        _valid_request_id(request_id)
        path = self._target(service_path, request_id)
        if path.exists():
            raise WorktreeError("exists")
        probe = self._run(
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
            cwd=service_path,
            check=False,
        )
        if probe.returncode != 0:
            raise WorktreeError("not_a_repository")
        common = Path(self._text(probe))
        if self._branch_exists(common, request_id):
            raise WorktreeError("exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._run(
            "worktree",
            "add",
            str(path),
            "-b",
            f"{BRANCH_PREFIX}{request_id}",
            "HEAD",
            cwd=service_path,
        )
        try:
            self._write_stamp(path, common)
        except OSError:
            self.discard(path, request_id)
            raise WorktreeError("stamp_failed") from None
        return path

    def find(self, service_path: Path, request_id: str) -> Path | None:
        _valid_request_id(request_id)
        path = self._target(service_path, request_id)
        return path if (path / ".git").exists() else None

    def finish(self, path: Path, request_id: str) -> Delivery | None:
        _valid_request_id(request_id)
        path = self._checked(path, request_id)
        self._run("add", "-A", cwd=path)
        staged = self._run("diff", "--cached", "--quiet", cwd=path, check=False)
        if staged.returncode == 0:  # nothing to deliver (N9)
            self.discard(path, request_id)
            return None
        if staged.returncode != 1:
            raise WorktreeError("git_diff_failed")
        config: list[str] = []
        for key, fallback in (
            ("user.name", FALLBACK_NAME),
            ("user.email", FALLBACK_EMAIL),
        ):
            got = self._run("config", key, cwd=path, check=False)
            if got.returncode != 0 or not self._text(got):
                config.append(f"{key}={fallback}")
        self._run(
            "commit",
            "--no-verify",
            "-q",
            "-m",
            f"orchestra: {request_id}",
            cwd=path,
            config=tuple(config),
        )
        sha = self._text(self._run("rev-parse", "HEAD", cwd=path))
        stat = self._text(
            self._run("diff", "--stat=200", "--no-color", f"{sha}^", sha, cwd=path)
        )
        return Delivery(f"{BRANCH_PREFIX}{request_id}@{sha[:7]}", stat)

    def remove(self, path: Path) -> None:
        request_id = _valid_request_id(path.name)
        path = self._checked(path, request_id)
        self._remove_dir(path)

    def discard(self, path: Path, request_id: str) -> None:
        _valid_request_id(request_id)
        path = self._checked(path, request_id)
        _, stamped = self._read_stamp(path)
        common = self._common_dir(path) if path.exists() else None
        if common is None and stamped is not None and stamped.is_dir():
            common = stamped
        self._remove_dir(path, common)
        if common is None:
            return
        self._run("worktree", "prune", git_dir=common, check=False)
        if self._branch_exists(common, request_id):
            self._run("branch", "-D", f"{BRANCH_PREFIX}{request_id}", git_dir=common)

    def _remove_dir(self, path: Path, common: Path | None = None) -> None:
        """Remove the worktree directory (branch untouched) and its stamp."""
        if path.exists():
            common = common or self._common_dir(path)
            if common is None:
                raise WorktreeError("git_worktree_failed")
            self._run("worktree", "remove", "--force", str(path), git_dir=common)
            if path.exists():  # git leaves a husk behind on some failures
                shutil.rmtree(path, ignore_errors=True)
                if path.exists():
                    raise WorktreeError("remove_failed")
        self._stamp(path).unlink(missing_ok=True)

    def sweep(self, now: datetime) -> list[WorktreeNotice]:
        notices: list[WorktreeNotice] = []
        if not self._root.is_dir():
            return notices
        for service_dir in sorted(self._root.iterdir()):
            if service_dir.name.startswith(".") or not service_dir.is_dir():
                continue
            for path in sorted(service_dir.iterdir()):
                if not path.is_dir() or not (path / ".git").exists():
                    continue
                try:
                    request_id = _valid_request_id(path.name)
                except WorktreeError:
                    continue
                notice = self._sweep_one(path, request_id, now)
                if notice is not None:
                    notices.append(notice)
        return notices

    def _sweep_one(
        self, path: Path, request_id: str, now: datetime
    ) -> WorktreeNotice | None:
        born, _ = self._read_stamp(path)
        if born is None:
            born = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        age = now - born
        key = str(path)
        if age >= self._ttl:
            try:
                self.remove(path)
            except WorktreeError as exc:
                logger.warning(
                    "orchestra.worktree_sweep_remove_failed",
                    request_id=request_id,
                    error=str(exc),
                )
                return None
            with self._lock:
                self._warned.discard(key)
            return WorktreeNotice(request_id, "removed")
        if age >= self._ttl - self._warn_before:
            with self._lock:
                if key in self._warned:
                    return None
                self._warned.add(key)
            return WorktreeNotice(request_id, "warning")
        return None
