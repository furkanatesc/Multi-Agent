"""Worker: claim loops, per-service lock, node heartbeat, backoff and drain.

No test sleeps for real seconds: waits are injected or bounded by events."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.orchestra.core.types import AgentSessionState
from src.orchestra.node.models import Claim, SessionReport
from src.orchestra.node.ports import HubUnavailable, NodeAuthError, WorktreeNotice
from src.orchestra.node.settings import NodeSettings
from src.orchestra.node.worker import Worker
from tests.orchestra.node.fakes import FakeTransport, make_claim

TIMEOUT = 5.0


def _settings(max_parallel: int = 1, runtime: str = "cli") -> NodeSettings:
    return NodeSettings(
        NAME="pc-1",
        HUB_URL="http://127.0.0.1:8000",
        TOKEN="t" * 32,
        WORKTREE_ROOT=Path("C:/wt"),
        RUNTIME=runtime,  # type: ignore[arg-type]
        MAX_PARALLEL=max_parallel,
    )


class FakeRunner:
    """Tracks concurrency per service; ``gate`` (if set) blocks each handle
    until it is set."""

    def __init__(self, on_handle: Any = None) -> None:
        self.handled: list[str] = []
        self.active: dict[str, int] = {}
        self.max_active: dict[str, int] = {}
        self.started = threading.Event()
        self.lock = threading.Lock()
        self.on_handle = on_handle
        self.reports = [SessionReport("svc-b", "cli", "sess-1", AgentSessionState.IDLE)]

    def sessions(self) -> list[SessionReport]:
        return list(self.reports)

    def handle(self, claim: Claim) -> None:
        svc = claim.service.name
        with self.lock:
            self.active[svc] = self.active.get(svc, 0) + 1
            self.max_active[svc] = max(self.max_active.get(svc, 0), self.active[svc])
        self.started.set()
        try:
            if self.on_handle is not None:
                self.on_handle(claim)
        finally:
            with self.lock:
                self.active[svc] -= 1
                self.handled.append(claim.request_id)


def _no_wait(stop: threading.Event, seconds: float) -> bool:
    return stop.is_set()


def _start(worker: Worker, stop: threading.Event) -> threading.Thread:
    t = threading.Thread(target=worker.run_forever, args=(stop,), daemon=True)
    t.start()
    return t


def _idle_until(stop: threading.Event, done: threading.Event) -> Any:
    def empty() -> None:
        if done.is_set():
            stop.set()
        else:
            stop.wait(0.005)

    return empty


def test_per_service_lock_serializes_two_claims_for_one_service() -> None:
    stop, both_claimed, done = threading.Event(), threading.Event(), threading.Event()
    transport = FakeTransport(
        claims=[make_claim(request_id="r-1"), make_claim(request_id="r-2")]
    )

    def on_handle(claim: Claim) -> None:
        if claim.request_id == "r-1":
            # Hold the service until the second loop has its claim, then a bit
            # longer, so an unserialized second handle would overlap.
            both_claimed.wait(TIMEOUT)
            threading.Event().wait(0.05)
        else:
            done.set()

    runner = FakeRunner(on_handle)
    original = transport.claim

    def claim(wait: float) -> Claim | None:
        got = original(wait)
        if got is not None and got.request_id == "r-2":
            both_claimed.set()
        return got

    transport.claim = claim  # type: ignore[method-assign]
    transport.on_claim_empty = _idle_until(stop, done)
    worker = Worker(
        _settings(max_parallel=2), transport, runner, wait=_no_wait, poll_seconds=0.01
    )
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert sorted(runner.handled) == ["r-1", "r-2"]
    assert runner.max_active == {"svc-b": 1}


def test_different_services_run_in_parallel() -> None:
    stop, b_started, done = threading.Event(), threading.Event(), threading.Event()
    transport = FakeTransport(
        claims=[
            make_claim(request_id="r-1", service="svc-b"),
            make_claim(request_id="r-2", service="svc-c"),
        ]
    )

    def on_handle(claim: Claim) -> None:
        if claim.request_id == "r-1":
            assert b_started.wait(TIMEOUT), "svc-c never ran beside svc-b"
            done.set()
        else:
            b_started.set()

    runner = FakeRunner(on_handle)
    transport.on_claim_empty = _idle_until(stop, done)
    worker = Worker(
        _settings(max_parallel=2), transport, runner, wait=_no_wait, poll_seconds=0.01
    )
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert sorted(runner.handled) == ["r-1", "r-2"]


def test_backoff_on_hub_unavailable_doubles_to_30_and_resets() -> None:
    stop = threading.Event()
    down = [HubUnavailable("ConnectError") for _ in range(7)]
    transport = FakeTransport(
        claims=[*down, make_claim(), HubUnavailable("ConnectError")]
    )
    delays: list[float] = []

    def wait(event: threading.Event, seconds: float) -> bool:
        delays.append(seconds)
        if len(delays) == 8:
            event.set()
        return event.is_set()

    worker = Worker(_settings(), transport, FakeRunner(), wait=wait, poll_seconds=0.01)
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert delays == [1, 2, 4, 8, 16, 30, 30, 1]


def test_stop_event_drains_the_current_run() -> None:
    stop, release = threading.Event(), threading.Event()
    transport = FakeTransport(claims=[make_claim(request_id="r-1")])
    runner = FakeRunner(lambda _c: release.wait(TIMEOUT))
    transport.on_claim_empty = lambda: stop.wait(0.005)
    worker = Worker(_settings(), transport, runner, wait=_no_wait, poll_seconds=0.01)
    t = _start(worker, stop)
    assert runner.started.wait(TIMEOUT)
    stop.set()
    t.join(0.1)
    assert t.is_alive()  # still draining the run in progress
    claims_at_stop = transport.names().count("claim")
    release.set()
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert runner.handled == ["r-1"]
    assert transport.names().count("claim") == claims_at_stop  # no new claim
    alive = [x for x in threading.enumerate() if x.name.startswith("orchestra-")]
    assert alive == []


def test_node_heartbeat_reports_capabilities_and_sessions() -> None:
    stop = threading.Event()
    transport = FakeTransport()
    transport.on_claim_empty = lambda: stop.wait(0.005)
    beats = threading.Event()
    original = transport.heartbeat

    def heartbeat(capabilities: Any, sessions: Any) -> None:
        original(capabilities, sessions)
        if transport.names().count("heartbeat") >= 2:
            beats.set()

    transport.heartbeat = heartbeat  # type: ignore[method-assign]
    worker = Worker(
        _settings(runtime="sdk"),
        transport,
        FakeRunner(),
        wait=_no_wait,
        poll_seconds=0.01,
        node_heartbeat_seconds=0.01,
        platform="win32",
    )
    t = _start(worker, stop)
    assert beats.wait(TIMEOUT)
    stop.set()
    t.join(TIMEOUT)
    assert not t.is_alive()
    beat = transport.last("heartbeat")
    assert beat["capabilities"] == ["runtime:sdk", "os:win32"]
    assert [s.session_ref for s in beat["sessions"]] == ["sess-1"]
    claim_waits = {kw["wait"] for n, kw in transport.calls if n == "claim"}
    assert claim_waits == {20.0}


def test_node_auth_error_stops_the_worker() -> None:
    stop = threading.Event()
    transport = FakeTransport(claims=[NodeAuthError()])
    worker = Worker(
        _settings(), transport, FakeRunner(), wait=_no_wait, poll_seconds=0.01
    )
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert stop.is_set()
    assert worker.fatal == "node_unauthorized"


def test_runner_crash_does_not_kill_the_loop() -> None:
    stop, done = threading.Event(), threading.Event()
    transport = FakeTransport(
        claims=[make_claim(request_id="r-1"), make_claim(request_id="r-2")]
    )

    def on_handle(claim: Claim) -> None:
        if claim.request_id == "r-1":
            raise RuntimeError("boom")
        done.set()

    runner = FakeRunner(on_handle)
    transport.on_claim_empty = _idle_until(stop, done)
    worker = Worker(_settings(), transport, runner, wait=_no_wait, poll_seconds=0.01)
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert runner.handled == ["r-1", "r-2"]


def test_main_refuses_to_start_on_bad_config(monkeypatch: Any, capsys: Any) -> None:
    from src.orchestra.node.__main__ import main

    monkeypatch.setenv("ORCHESTRA_NODE_NAME", "pc-1")
    monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://8.8.8.8:8000")
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", "z" * 40)
    monkeypatch.setenv("ORCHESTRA_NODE_WORKTREE_ROOT", "C:/wt")
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "cli")
    assert main() == 2
    err = capsys.readouterr().err
    assert "ORCHESTRA_NODE_HUB_URL" in err
    assert "z" * 40 not in err


def test_main_refuses_to_run_agents_without_a_runtime(
    monkeypatch: Any, capsys: Any
) -> None:
    """Task 8 wired the runtimes: the node still refuses to start (exit 2)
    when its runtime cannot work (here: no claude CLI; sdk without a key)."""
    from src.orchestra.node.__main__ import main

    monkeypatch.setenv("ORCHESTRA_NODE_NAME", "pc-1")
    monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", "z" * 40)
    monkeypatch.setenv("ORCHESTRA_NODE_WORKTREE_ROOT", "C:/wt")
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "cli")
    monkeypatch.setenv("ORCHESTRA_NODE_CLAUDE_PATH", "C:/nowhere/no-claude.exe")
    assert main() == 2
    assert "claude CLI not found" in capsys.readouterr().err
    monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", "z" * 40)  # main() scrubbed it
    monkeypatch.setenv("ORCHESTRA_NODE_RUNTIME", "sdk")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main() == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_stop_handler_sets_stop_then_aborts() -> None:
    import signal

    import pytest

    from src.orchestra.node.__main__ import install_stop_handler

    stop = threading.Event()
    previous = signal.getsignal(signal.SIGINT)
    sigbreak = getattr(signal, "SIGBREAK", None)
    previous_break = None if sigbreak is None else signal.getsignal(sigbreak)
    try:
        install_stop_handler(stop)
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)
        handler(signal.SIGINT, None)
        assert stop.is_set()
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGINT, None)
    finally:
        signal.signal(signal.SIGINT, previous)
        if sigbreak is not None:
            signal.signal(sigbreak, previous_break)


def test_unexpected_claim_error_backs_off_instead_of_killing_the_loop() -> None:
    stop, done = threading.Event(), threading.Event()
    transport = FakeTransport(claims=[ValueError("odd"), make_claim(request_id="r-1")])
    delays: list[float] = []

    def wait(event: threading.Event, seconds: float) -> bool:
        delays.append(seconds)
        return event.is_set()

    runner = FakeRunner(lambda _c: done.set())
    transport.on_claim_empty = _idle_until(stop, done)
    worker = Worker(_settings(), transport, runner, wait=wait, poll_seconds=0.01)
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert delays == [1]
    assert runner.handled == ["r-1"]
    assert worker.fatal is None


def test_all_claim_loops_dying_is_fatal() -> None:
    stop = threading.Event()
    worker = Worker(
        _settings(max_parallel=2),
        FakeTransport(),
        FakeRunner(),
        wait=_no_wait,
        poll_seconds=0.01,
    )

    def crash(_stop: threading.Event) -> None:
        raise RuntimeError("bug")

    worker._claim_loop = crash  # type: ignore[method-assign]
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert worker.fatal == "claim_loops_died"
    assert stop.is_set()


class _SweepingWorktrees:
    """Just the sweep part of the port: scripted notices, optional failure."""

    def __init__(self, batches: list[Any]) -> None:
        self.batches = batches
        self.calls = 0
        self.twice = threading.Event()

    def sweep(self, now: Any) -> list[WorktreeNotice]:
        self.calls += 1
        if self.calls >= 2:
            self.twice.set()
        batch = self.batches.pop(0) if self.batches else []
        if isinstance(batch, Exception):
            raise batch
        assert now.tzinfo is not None
        return list(batch)


def test_worker_sweeps_worktrees_and_posts_notices_despite_failures() -> None:
    stop = threading.Event()
    transport = FakeTransport()
    transport.on_claim_empty = lambda: stop.wait(0.005)
    transport.fail_on["post_worktree_notice"] = HubUnavailable("down")
    sweeping = _SweepingWorktrees(
        [
            [WorktreeNotice("req-1", "warning"), WorktreeNotice("req-2", "removed")],
            RuntimeError("git exploded"),
            [WorktreeNotice("req-3", "removed")],
        ]
    )
    worker = Worker(
        _settings(),
        transport,
        FakeRunner(),
        wait=_no_wait,
        poll_seconds=0.01,
        worktrees=sweeping,  # type: ignore[arg-type]
        sweep_seconds=0.01,
    )
    t = _start(worker, stop)
    assert sweeping.twice.wait(TIMEOUT)
    deadline = threading.Event()
    while transport.names().count("post_worktree_notice") < 3 and not deadline.wait(
        0.01
    ):
        if sweeping.calls > 50:
            break
    stop.set()
    t.join(TIMEOUT)
    assert not t.is_alive()
    posted = [
        (kw["request_id"], kw["kind"])
        for n, kw in transport.calls
        if n == "post_worktree_notice"
    ]
    # the first post failing did not stop the second, nor the later sweeps
    assert posted[:2] == [("req-1", "warning"), ("req-2", "removed")]
    assert ("req-3", "removed") in posted
    assert worker.fatal is None


class _FakeDocWatcher:
    def __init__(self, auth_error: bool = False) -> None:
        self.auth_error = auth_error
        self.started = threading.Event()

    def run(
        self,
        stop: threading.Event,
        on_auth_error: Callable[[], None] | None = None,
    ) -> None:
        self.started.set()
        if self.auth_error and on_auth_error is not None:
            on_auth_error()
            return
        stop.wait(TIMEOUT)


def test_worker_runs_doc_watcher_and_waits_for_it_on_stop() -> None:
    stop = threading.Event()
    transport = FakeTransport()
    transport.on_claim_empty = lambda: stop.wait(0.005)
    watcher = _FakeDocWatcher()
    worker = Worker(
        _settings(),
        transport,
        FakeRunner(),
        wait=_no_wait,
        poll_seconds=0.01,
        doc_watcher=watcher,  # type: ignore[arg-type]
    )
    t = _start(worker, stop)
    assert watcher.started.wait(TIMEOUT)
    stop.set()
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert worker.fatal is None


def test_doc_watcher_auth_error_is_fatal() -> None:
    stop = threading.Event()
    transport = FakeTransport()
    transport.on_claim_empty = lambda: stop.wait(0.005)
    worker = Worker(
        _settings(),
        transport,
        FakeRunner(),
        wait=_no_wait,
        poll_seconds=0.01,
        doc_watcher=_FakeDocWatcher(auth_error=True),  # type: ignore[arg-type]
    )
    t = _start(worker, stop)
    t.join(TIMEOUT)
    assert not t.is_alive()
    assert worker.fatal == "node_unauthorized"
