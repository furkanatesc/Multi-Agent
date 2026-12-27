"""The node's main loop: presence heartbeat plus ``MAX_PARALLEL`` claim loops.

- The heartbeat thread reports capabilities (``runtime:<cli|sdk>``,
  ``os:<platform>``) and the runner's sessions every
  ``NODE_HEARTBEAT_SECONDS``.
- Each claim loop long-polls ``claim(CLAIM_WAIT_SECONDS)`` and hands a claim
  to the runner under a per-service lock: one request per service at a time
  on this node. While a claim waits for its service's lock, a
  :class:`LeaseKeeper` keeps its lease; if the lease is lost meanwhile, the
  claim is dropped (the hub has already reaped it).
- ``HubUnavailable`` (and any other claim error) backs off 1 → 2 → … → 30 s;
  a successful claim call resets the delay. ``NodeAuthError`` is fatal: the
  worker records ``fatal`` and sets the stop event. Should every claim loop
  die anyway (a bug), the worker records ``fatal = "claim_loops_died"`` and
  stops, so the process exits non-zero instead of idling unseen.
- With ``worktrees`` given, a sweep thread runs ``worktrees.sweep(now)`` at
  start and then every ``sweep_seconds`` (hourly) and posts each notice to
  the hub; any failure is logged by class name and never stops the worker.
- With ``doc_watcher`` given, a thread runs it (scan at start, then every
  interval); a hub that refuses the token is fatal like for the other loops.
- Stopping drains: no loop claims again once ``stop`` is set, and
  ``run_forever`` returns only after every run in progress has reported. A
  claim that arrives while stopping is still run (the node holds its lease).
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from src.core.logging import logger
from src.orchestra.node.doc_watch import DocWatcher
from src.orchestra.node.lease import LeaseKeeper
from src.orchestra.node.models import Claim, SessionReport
from src.orchestra.node.ports import (
    CLAIM_WAIT_SECONDS,
    HEARTBEAT_SECONDS,
    NODE_HEARTBEAT_SECONDS,
    NodeAuthError,
    NodeTransport,
    Worktrees,
)
from src.orchestra.node.settings import NodeSettings

BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 30.0
SWEEP_SECONDS = 3600.0


class ClaimHandler(Protocol):
    """What the worker needs of the :class:`~src.orchestra.node.runner.Runner`."""

    def handle(self, claim: Claim) -> None: ...

    def sessions(self) -> list[SessionReport]: ...


def _wait(stop: threading.Event, seconds: float) -> bool:
    return stop.wait(seconds)


class Worker:
    def __init__(
        self,
        settings: NodeSettings,
        transport: NodeTransport,
        runner: ClaimHandler,
        *,
        wait: Callable[[threading.Event, float], bool] = _wait,
        poll_seconds: float = 0.5,
        node_heartbeat_seconds: float = NODE_HEARTBEAT_SECONDS,
        lease_seconds: float = HEARTBEAT_SECONDS,
        claim_wait: float = CLAIM_WAIT_SECONDS,
        platform: str = sys.platform,
        worktrees: Worktrees | None = None,
        sweep_seconds: float = SWEEP_SECONDS,
        doc_watcher: DocWatcher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._t = transport
        self._runner = runner
        self._wait = wait  # backoff sleep; returns True once stopping
        self._poll = poll_seconds
        self._beat_every = node_heartbeat_seconds
        self._lease_seconds = lease_seconds
        self._claim_wait = claim_wait
        self._platform = platform
        self._worktrees = worktrees
        self._sweep_every = sweep_seconds
        self._docs = doc_watcher
        self._clock = clock
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self.fatal: str | None = None

    def capabilities(self) -> list[str]:
        return [f"runtime:{self._settings.RUNTIME}", f"os:{self._platform}"]

    def run_forever(self, stop: threading.Event) -> None:
        threads = [
            threading.Thread(
                target=self._heartbeat_loop,
                args=(stop,),
                name="orchestra-heartbeat",
                daemon=True,
            )
        ]
        threads += [
            threading.Thread(
                target=self._claim_thread,
                args=(stop,),
                name=f"orchestra-claim-{i}",
                daemon=True,
            )
            for i in range(self._settings.MAX_PARALLEL)
        ]
        sweeper: threading.Thread | None = None
        if self._worktrees is not None:
            sweeper = threading.Thread(
                target=self._sweep_loop,
                args=(stop, self._worktrees),
                name="orchestra-sweep",
                daemon=True,
            )
        doc_thread: threading.Thread | None = None
        if self._docs is not None:
            doc_thread = threading.Thread(
                target=self._docs.run,
                args=(stop, lambda: self._fatal(stop, "node_unauthorized")),
                name="orchestra-docs",
                daemon=True,
            )
        logger.info(
            "orchestra.node_start",
            node=self._settings.NAME,
            loops=self._settings.MAX_PARALLEL,
            runtime=self._settings.RUNTIME,
        )
        for t in threads:
            t.start()
        heartbeat, loops = threads[0], threads[1:]
        if sweeper is not None:
            sweeper.start()
        if doc_thread is not None:
            doc_thread.start()
        for t in loops:  # join with a timeout so Ctrl+C reaches the main thread
            while t.is_alive():
                t.join(self._poll)
        if not stop.is_set():  # every claim loop ended without being stopped
            self._fatal(stop, "claim_loops_died")
        while heartbeat.is_alive():
            heartbeat.join(self._poll)
        while sweeper is not None and sweeper.is_alive():
            sweeper.join(self._poll)
        while doc_thread is not None and doc_thread.is_alive():
            doc_thread.join(self._poll)
        logger.info("orchestra.node_stopped", node=self._settings.NAME)

    # -- loops -----------------------------------------------------------------------

    def _fatal(self, stop: threading.Event, reason: str) -> None:
        self.fatal = reason
        logger.error("orchestra.node_fatal", reason=reason)
        stop.set()

    def _heartbeat_loop(self, stop: threading.Event) -> None:
        while True:
            try:
                self._t.heartbeat(self.capabilities(), self._runner.sessions())
            except NodeAuthError:
                self._fatal(stop, "node_unauthorized")
                return
            except Exception as exc:
                logger.warning(
                    "orchestra.node_heartbeat_failed", error=type(exc).__name__
                )
            if stop.wait(self._beat_every):
                return

    def _sweep_loop(self, stop: threading.Event, worktrees: Worktrees) -> None:
        while True:
            try:
                for notice in worktrees.sweep(self._clock()):
                    try:
                        self._t.post_worktree_notice(notice.request_id, notice.kind)
                    except NodeAuthError:
                        self._fatal(stop, "node_unauthorized")
                        return
                    except Exception as exc:
                        logger.warning(
                            "orchestra.node_worktree_notice_failed",
                            request_id=notice.request_id,
                            error=type(exc).__name__,
                        )
            except Exception as exc:
                logger.warning("orchestra.node_sweep_failed", error=type(exc).__name__)
            if stop.wait(self._sweep_every):
                return

    def _claim_thread(self, stop: threading.Event) -> None:
        try:
            self._claim_loop(stop)
        except Exception as exc:
            logger.error("orchestra.node_claim_loop_crashed", error=type(exc).__name__)

    def _claim_loop(self, stop: threading.Event) -> None:
        delay = BACKOFF_INITIAL
        while not stop.is_set():
            try:
                claim = self._t.claim(self._claim_wait)
            except NodeAuthError:
                self._fatal(stop, "node_unauthorized")
                return
            except Exception as exc:  # HubError mostly; never let the loop die
                logger.warning(
                    "orchestra.node_claim_failed",
                    error=type(exc).__name__,
                    retry_in=delay,
                )
                if self._wait(stop, delay):
                    return
                delay = min(delay * 2, BACKOFF_MAX)
                continue
            delay = BACKOFF_INITIAL
            if claim is not None:
                self._run(claim)

    def _lock_for(self, service: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(service, threading.Lock())

    def _run(self, claim: Claim) -> None:
        rid = claim.request_id
        lock = self._lock_for(claim.service.name)
        if not lock.acquire(blocking=False):
            logger.info("orchestra.node_service_busy", request_id=rid)
            with LeaseKeeper(self._t, rid, self._lease_seconds) as keeper:
                lock.acquire()
            if keeper.lost:
                lock.release()
                logger.warning("orchestra.node_claim_dropped", request_id=rid)
                return
        try:
            self._runner.handle(claim)
        except Exception as exc:
            logger.error(
                "orchestra.node_handle_crashed",
                request_id=rid,
                error=type(exc).__name__,
            )
        finally:
            lock.release()
