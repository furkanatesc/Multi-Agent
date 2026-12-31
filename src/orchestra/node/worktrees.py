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
  ``.git`` file's mtime.
- **Removal.** ``git worktree remove`` is never used (on Git for Windows it
  deletes the contents of directory junctions). The directory is removed
  here: links and junctions are unlinked without following them, the rest is
  ``shutil.rmtree``'d, then ``git worktree prune`` drops the registration.
- **Sweep.** Worktrees older than ``WORKTREE_TTL`` are removed (branch kept)
  and reported as ``removed``; those within ``WORKTREE_WARN_BEFORE`` of expiry
  are reported once as ``warning``. The "once" is per process: a set of
  worktree paths already warned; a restart may repeat a warning (harmless).
- **Trust.** The agent controls the worktree's contents, including its
  ``.git`` gitfile. So git never discovers a repository from inside a
  worktree: every call on one passes ``--git-dir=<common>/worktrees/<admin>``
  and ``--work-tree=<path>``. ``<common>`` comes from the stamp (outside the
  tree); ``<admin>`` is found by scanning ``<common>/worktrees/*/gitdir`` for
  the entry that points at this path. ``finish`` REQUIRES a valid stamp: an
  absolute, existing common dir outside the worktree root, which must equal
  what ``git rev-parse --git-common-dir`` says from the recorded service
  working copy (stamp line 3), so a rewritten stamp cannot redirect it. It
  also checks that ``HEAD`` is ``refs/heads/orchestra/<id>`` and that the
  gitfile still points at the admin dir (else ``worktree_tampered``: nothing
  committed, nothing deleted). It refuses any link or junction in the tree
  (``link_in_worktree``) and staged gitlinks (``nested_repository``).
  ``discard``/``remove``/sweep take the stamp's common dir, or, with no stamp,
  a candidate from the gitfile that must not lie under the root and must have
  the path registered; otherwise they only remove the directory. The child env
  drops every
  inherited ``GIT_*`` variable and sets ``GIT_CEILING_DIRECTORIES``;
  ``core.fsmonitor`` / ``core.untrackedCache`` are forced off, hooks point at
  the null device, diffs skip external drivers and textconv.
- **Identity.** ``user.name`` and ``user.email`` each fall back on their own
  to ``Orchestra Node`` / ``orchestra@localhost`` when unset.
- **Safety.** Request ids are untrusted: a strict pattern is enforced before
  any git call or path join. A path handed to ``finish``/``remove``/
  ``discard`` must be exactly ``<root>/<service>/<request_id>``, and
  ``discard`` deletes only the branch ``orchestra/<request_id>``.
- **Git calls.** List argv, never a shell, 60 s timeout, no prompts, repository
  hooks disabled (``core.hooksPath`` set to the null device, plus
  ``--no-verify``), no signing. Errors become
  :class:`WorktreeError` with a short code; git's stderr (which may carry file
  names or contents) is never kept or logged, only the subcommand and the
  return code.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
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
        work_tree: Path | None = None,
        config: tuple[str, ...] = (),
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        argv = [
            self._git,
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.quotepath=false",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
        ]
        if sys.platform == "win32":
            argv += ["-c", "core.longpaths=true"]
        for item in config:
            argv += ["-c", item]
        if cwd is not None:
            argv += ["-C", str(cwd)]
        if git_dir is not None:
            argv += ["--git-dir", str(git_dir)]
        if work_tree is not None:
            argv += ["--work-tree", str(work_tree)]
        argv += [sub, *args]
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CEILING_DIRECTORIES"] = str(self._root.resolve())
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

    @staticmethod
    def _same(a: Path | str, b: Path | str) -> bool:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
            os.path.realpath(b)
        )

    @staticmethod
    def _resolve_in(base: Path, value: str) -> Path:
        """`value` as a path; a relative one is relative to `base`, the
        directory of the file that holds it."""
        v = Path(value)
        return v if v.is_absolute() else base / v

    def _under_root(self, p: Path) -> bool:
        return Path(os.path.realpath(p)).is_relative_to(
            Path(os.path.realpath(self._root))
        )

    def _admin_for(self, common: Path, path: Path) -> Path | None:
        """The admin dir under `common` that is registered for `path`; read
        from the repository, never from the worktree."""
        admins = common / "worktrees"
        if not admins.is_dir():
            return None
        for admin in admins.iterdir():
            try:
                target = (admin / "gitdir").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if target and self._same(self._resolve_in(admin, target), path / ".git"):
                return admin
        return None

    def _trusted_common(self, path: Path) -> Path | None:
        """The repository git dir of the worktree at `path`, for cleanup only:
        the stamp's, else a candidate from the worktree's gitfile that has
        `path` registered in it. Never one under the worktree root (the agent
        can build a repository there)."""
        _, stamped, _ = self._read_stamp_full(path)
        if stamped is not None and stamped.is_dir() and not self._under_root(stamped):
            return stamped
        if not (path / ".git").exists():
            return None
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
        if done.returncode != 0 or not out:
            return None
        candidate = Path(out)
        if self._under_root(candidate):
            return None
        return candidate if self._admin_for(candidate, path) is not None else None

    def _stamped_common(self, path: Path) -> Path:
        """For ``finish``: the stamp's common dir, fully verified."""
        _, common, service = self._read_stamp_full(path)
        if (
            common is None
            or service is None
            or not common.is_absolute()
            or not common.is_dir()
            or self._under_root(common)
            or not service.is_absolute()
            or not service.is_dir()
        ):
            raise WorktreeError("worktree_tampered")
        probe = self._run(
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
            cwd=service,
            check=False,
        )
        out = self._text(probe)
        if probe.returncode != 0 or not out or not self._same(out, common):
            raise WorktreeError("worktree_tampered")
        return common

    def _wt_run(
        self,
        admin: Path,
        path: Path,
        sub: str,
        *args: str,
        config: tuple[str, ...] = (),
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            sub, *args, git_dir=admin, work_tree=path, config=config, check=check
        )

    def _trusted_admin(self, path: Path, request_id: str) -> Path:
        """The admin dir of `path`, after the tamper checks; raises
        ``worktree_tampered`` (touching nothing) when the worktree no longer
        is what ``create`` made."""
        common = self._stamped_common(path)
        admin = self._admin_for(common, path)
        if admin is None:
            raise WorktreeError("worktree_tampered")
        try:
            gitfile = (path / ".git").read_text(encoding="utf-8").strip()
        except OSError:
            raise WorktreeError("worktree_tampered") from None
        if not gitfile.startswith("gitdir:") or not self._same(
            self._resolve_in(path, gitfile[len("gitdir:") :].strip()), admin
        ):
            raise WorktreeError("worktree_tampered")
        head = self._wt_run(admin, path, "symbolic-ref", "-q", "HEAD", check=False)
        if head.returncode != 0 or self._text(head) != (
            f"refs/heads/{BRANCH_PREFIX}{request_id}"
        ):
            raise WorktreeError("worktree_tampered")
        return admin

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

    def _write_stamp(self, path: Path, git_dir: Path, service: Path) -> None:
        stamp = self._stamp(path)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(
            f"{datetime.now(UTC).isoformat()}\n{git_dir}\n{service.resolve()}\n",
            encoding="utf-8",
        )

    def _read_stamp(self, path: Path) -> tuple[datetime | None, Path | None]:
        born, git_dir, _ = self._read_stamp_full(path)
        return born, git_dir

    def _read_stamp_full(
        self, path: Path
    ) -> tuple[datetime | None, Path | None, Path | None]:
        try:
            lines = self._stamp(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            return None, None, None
        born: datetime | None = None
        try:
            parsed = datetime.fromisoformat(lines[0])
            born = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (IndexError, ValueError):
            pass
        git_dir = Path(lines[1]) if len(lines) > 1 and lines[1] else None
        service = Path(lines[2]) if len(lines) > 2 and lines[2] else None
        return born, git_dir, service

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
        # The worktree's cwd is the repository root, while planning ran in
        # the service folder: a service in a subfolder would shift every plan
        # path (``src/x.py`` → ``sub/src/x.py``) or hit a root-level file of
        # the same name outside the service. Fail closed (P3 follow-on).
        prefix = self._run("rev-parse", "--show-prefix", cwd=service_path, check=False)
        if prefix.returncode != 0 or self._text(prefix):
            raise WorktreeError("service_not_repo_root")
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
            config=("worktree.useRelativePaths=false",),
        )
        try:
            self._write_stamp(path, common, service_path)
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
        admin = self._trusted_admin(path, request_id)
        if self._contains_link(path):
            raise WorktreeError("link_in_worktree")
        self._wt_run(admin, path, "add", "-A")
        raw = self._text(
            self._wt_run(admin, path, "diff", "--cached", "--raw", "--no-ext-diff")
        )
        for line in raw.splitlines():
            modes = line.lstrip(":").split()[:2]
            if "160000" in modes:
                raise WorktreeError("nested_repository")
        if not raw:  # nothing to deliver (N9)
            self.discard(path, request_id)
            return None
        config: list[str] = []
        for key, fallback in (
            ("user.name", FALLBACK_NAME),
            ("user.email", FALLBACK_EMAIL),
        ):
            got = self._wt_run(admin, path, "config", key, check=False)
            if got.returncode != 0 or not self._text(got):
                config.append(f"{key}={fallback}")
        self._wt_run(
            admin,
            path,
            "commit",
            "--no-verify",
            "-q",
            "-m",
            f"orchestra: {request_id}",
            config=tuple(config),
        )
        sha = self._text(self._wt_run(admin, path, "rev-parse", "HEAD"))
        stat = self._text(
            self._wt_run(
                admin,
                path,
                "diff",
                "--stat=200",
                "--no-color",
                "--no-ext-diff",
                "--no-textconv",
                f"{sha}^",
                sha,
            )
        )
        return Delivery(f"{BRANCH_PREFIX}{request_id}@{sha[:7]}", stat)

    def remove(self, path: Path) -> None:
        request_id = _valid_request_id(path.name)
        path = self._checked(path, request_id)
        self._remove_dir(path, self._trusted_common(path))

    def discard(self, path: Path, request_id: str) -> None:
        _valid_request_id(request_id)
        path = self._checked(path, request_id)
        common = self._trusted_common(path)
        self._remove_dir(path, common)
        if common is None:
            return
        self._run("worktree", "prune", git_dir=common, check=False)
        if self._branch_exists(common, request_id):
            self._run("branch", "-D", f"{BRANCH_PREFIX}{request_id}", git_dir=common)

    @staticmethod
    def _is_link(p: str | Path) -> bool:
        """A symlink or (Windows) reparse point such as a junction."""
        try:
            st = os.lstat(p)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

    def _walk_dirs(self, top: Path) -> list[Path]:
        """Every real directory under `top` (links are never followed)."""
        found = [top]
        i = 0
        while i < len(found):
            try:
                with os.scandir(found[i]) as it:
                    for entry in it:
                        if not self._is_link(entry.path) and entry.is_dir(
                            follow_symlinks=False
                        ):
                            found.append(Path(entry.path))
            except OSError:
                pass
            i += 1
        return found

    def _links_in(self, top: Path) -> list[str]:
        links: list[str] = []
        for d in self._walk_dirs(top):
            try:
                with os.scandir(d) as it:
                    links += [e.path for e in it if self._is_link(e.path)]
            except OSError:
                pass
        return links

    def _contains_link(self, top: Path) -> bool:
        return bool(self._links_in(top))

    def _delete_tree(self, path: Path) -> None:
        """Delete `path` without ever touching a link's target."""
        if self._is_link(path):  # the root of the tree is itself a link
            try:
                os.rmdir(path)
            except OSError:
                os.unlink(path)
            return
        for link in self._links_in(path):
            try:
                os.rmdir(link)  # junction or directory symlink
            except OSError:
                try:
                    os.unlink(link)  # file symlink
                except OSError:
                    pass

        def onexc(func: object, p: str, exc: BaseException) -> None:
            if self._is_link(p):
                return
            try:
                os.chmod(p, stat.S_IWRITE)
                func(p)  # type: ignore[operator]
            except OSError:
                pass

        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=onexc)
        else:  # Python 3.11 (CI floor): `onexc` is 3.12+, `onerror` gets exc_info

            def onerror(func: object, p: str, info: object) -> None:
                onexc(func, p, OSError())

            shutil.rmtree(path, onerror=onerror)

    def _remove_dir(self, path: Path, common: Path | None) -> None:
        """Remove the worktree directory (branch untouched) and its stamp.
        `common` is a trusted repository git dir (or None); it is only used to
        prune the registration, and ``git worktree remove`` is never run."""
        if os.path.lexists(path):
            try:
                self._delete_tree(path)
            except OSError:
                pass
            if os.path.lexists(path):
                raise WorktreeError("remove_failed")
        if common is not None:
            self._run("worktree", "prune", git_dir=common, check=False)
        self._stamp(path).unlink(missing_ok=True)
        with self._lock:
            self._warned.discard(str(path.resolve()))

    def sweep(self, now: datetime) -> list[WorktreeNotice]:
        notices: list[WorktreeNotice] = []
        if not self._root.is_dir():
            return notices
        for service_dir in sorted(self._root.iterdir()):
            # A link planted at <root>/<svc> or <root>/<svc>/<rid> is never
            # followed: the sweep would otherwise delete whatever it points to.
            if (
                service_dir.name.startswith(".")
                or self._is_link(service_dir)
                or not service_dir.is_dir()
            ):
                continue
            candidates: dict[str, Path] = {}
            for child in service_dir.iterdir():
                if (
                    not child.name.startswith(".")
                    and not self._is_link(child)
                    and child.is_dir()
                ):
                    candidates[child.name] = child
            stamps = service_dir / STAMP_DIR
            if stamps.is_dir():
                for stamp in stamps.iterdir():
                    candidates.setdefault(stamp.name, service_dir / stamp.name)
            for name in sorted(candidates):
                path = candidates[name]
                if self._is_link(path):
                    continue  # a stamp naming a planted link
                try:
                    request_id = _valid_request_id(name)
                except WorktreeError:
                    continue
                stamped = self._stamp(path).exists()
                if not stamped and not (path / ".git").exists():
                    continue  # not ours
                notice = self._sweep_one(path, request_id, now)
                if notice is not None:
                    notices.append(notice)
        return notices

    def _sweep_one(
        self, path: Path, request_id: str, now: datetime
    ) -> WorktreeNotice | None:
        born, _ = self._read_stamp(path)
        if born is None:
            try:
                mark = (
                    self._stamp(path) if self._stamp(path).exists() else path / ".git"
                )
                born = datetime.fromtimestamp(mark.stat().st_mtime, tz=UTC)
            except OSError:
                return None
        age = now - born
        key = str(path.resolve())
        if age >= self._ttl:
            existed = path.exists()
            try:
                if existed:
                    self._checked(path, request_id)  # exactly <root>/<svc>/<rid>
                self._remove_dir(path, self._trusted_common(path))
            except WorktreeError as exc:
                logger.warning(
                    "orchestra.worktree_sweep_remove_failed",
                    request_id=request_id,
                    error=str(exc),
                )
                return None
            return WorktreeNotice(request_id, "removed") if existed else None
        if age >= self._ttl - self._warn_before and path.exists():
            with self._lock:
                if key in self._warned:
                    return None
                self._warned.add(key)
            return WorktreeNotice(request_id, "warning")
        return None
