"""Doc watcher: posts this node's services' docs to the hub when they change.

For every service of THIS node (``ServiceInfo.path`` set; a foreign service
has no path and is never touched) the ``docs`` globs are expanded under the
service path. A match is read only if it

- stays inside the service path (globs with ``..`` or an absolute/drive part
  are ignored; the resolved file must be inside the resolved service path),
- has no symlink, junction or other reparse point on its way from the service
  path down (so a link never leads the watcher out of the service folder),
- is a regular file outside ``.git``,
- is at most :data:`MAX_DOC_BYTES` and strict UTF-8.

The SHA-256 of the last posted text per ``(service, relative path)`` is kept
in memory; only changed files are posted (``post_doc``), so after a node
restart everything is posted once. A failed post is retried on the next scan.
Failures are logged by class name only (never a path's content); a
``NodeAuthError`` ends the loop through ``on_auth_error``.
"""

from __future__ import annotations

import hashlib
import stat
import threading
from collections.abc import Callable, Sequence
from pathlib import Path, PurePath
from typing import Protocol

from src.core.logging import logger
from src.orchestra.node.models import ServiceInfo
from src.orchestra.node.ports import NodeAuthError

MAX_DOC_BYTES = 1_000_000  # 1 MB
DEFAULT_INTERVAL = 300.0
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT (junctions, mount points)


class DocPoster(Protocol):
    def post_doc(self, service: str, path: str, text: str) -> int: ...


def _wait(stop: threading.Event, seconds: float) -> bool:
    return stop.wait(seconds)


def _is_link(path: Path) -> bool:
    st = path.lstat()
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & _REPARSE_POINT
    )


def _safe_pattern(pattern: str) -> bool:
    p = PurePath(pattern)
    return bool(pattern.strip()) and not p.anchor and ".." not in p.parts


def _candidates(root: Path, pattern: str) -> list[Path]:
    """Files under `root` matching `pattern` that are safe to read."""
    if not _safe_pattern(pattern):
        return []
    real_root = root.resolve()
    out: list[Path] = []
    for match in root.glob(pattern):
        try:
            rel = match.relative_to(root)
            if any(part.casefold() == ".git" for part in rel.parts):
                continue
            cur = root
            linked = False
            for part in rel.parts:
                cur = cur / part
                if _is_link(cur):
                    linked = True
                    break
            if linked or not stat.S_ISREG(match.lstat().st_mode):
                continue
            match.resolve().relative_to(real_root)
        except (OSError, ValueError):
            continue
        out.append(match)
    return out


def _read_text(path: Path) -> str | None:
    """The file's text, or None if too big or not strict UTF-8."""
    with path.open("rb") as fh:
        data = fh.read(MAX_DOC_BYTES + 1)
    if len(data) > MAX_DOC_BYTES:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class DocWatcher:
    def __init__(
        self,
        transport: DocPoster,
        services: Callable[[], Sequence[ServiceInfo]],
        interval: float = DEFAULT_INTERVAL,
        *,
        wait: Callable[[threading.Event, float], bool] = _wait,
    ) -> None:
        self._t = transport
        self._services = services
        self._interval = interval
        self._wait = wait
        self.known: dict[tuple[str, str], str] = {}

    def scan(self) -> int:
        """One pass over this node's services; the number of docs posted.
        ``NodeAuthError`` propagates; any other per-file failure is logged by
        class name and the pass goes on."""
        posted = 0
        for svc in self._services():
            if not svc.path:
                continue
            root = Path(svc.path)
            seen: set[str] = set()
            for pattern in svc.docs:
                try:
                    files = _candidates(root, pattern)
                except (OSError, ValueError, NotImplementedError) as exc:
                    logger.warning(
                        "orchestra.doc_glob_failed",
                        service=svc.name,
                        error=type(exc).__name__,
                    )
                    continue
                for file in files:
                    rel = file.relative_to(root).as_posix()
                    if rel in seen:
                        continue
                    seen.add(rel)
                    posted += self._post_if_changed(svc.name, rel, file)
        return posted

    def _post_if_changed(self, service: str, rel: str, file: Path) -> int:
        try:
            text = _read_text(file)
            if text is None:
                return 0
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if self.known.get((service, rel)) == digest:
                return 0
            self._t.post_doc(service, rel, text)
        except NodeAuthError:
            raise
        except Exception as exc:
            logger.warning(
                "orchestra.doc_post_failed", service=service, error=type(exc).__name__
            )
            return 0
        self.known[(service, rel)] = digest
        return 1

    def run(
        self, stop: threading.Event, on_auth_error: Callable[[], None] | None = None
    ) -> None:
        """Scan now and then every ``interval`` seconds until `stop`."""
        while True:
            try:
                self.scan()
            except NodeAuthError:
                if on_auth_error is not None:
                    on_auth_error()
                return
            except Exception as exc:
                logger.warning("orchestra.doc_scan_failed", error=type(exc).__name__)
            if self._wait(stop, self._interval):
                return
