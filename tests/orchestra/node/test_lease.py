"""LeaseKeeper: which hub answers lose the lease and which are transient."""

from __future__ import annotations

import threading

import pytest

from src.orchestra.node.lease import LeaseKeeper
from src.orchestra.node.ports import HubConflict, HubError, HubRefused, HubUnavailable
from tests.orchestra.node.fakes import FakeTransport


class _Beats(FakeTransport):
    """Raises `errors` in order, then succeeds; counts beats."""

    def __init__(self, errors: list[HubError]) -> None:
        super().__init__()
        self._errors = errors
        self.beats = 0
        self.done = threading.Event()

    def lease(self, request_id: str) -> None:
        self.beats += 1
        if self._errors:
            raise self._errors.pop(0)
        self.done.set()


@pytest.mark.parametrize(
    "error", [HubConflict("retry"), HubUnavailable("ConnectError")]
)
def test_transient_errors_keep_the_lease(error: HubError) -> None:
    t = _Beats([error, error])
    with LeaseKeeper(t, "req-1", 0.001) as keeper:
        assert t.done.wait(5)
    assert not keeper.lost
    assert t.beats >= 3


@pytest.mark.parametrize(
    "error",
    [
        HubConflict("not_running"),
        HubConflict("claim_lost"),
        HubRefused(404, "unknown_request"),
    ],
)
def test_stale_or_refused_loses_the_lease(error: HubError) -> None:
    t = _Beats([error])
    with LeaseKeeper(t, "req-1", 0.001) as keeper:
        for _ in range(5000):
            if keeper.lost:
                break
            threading.Event().wait(0.001)
    assert keeper.lost
    assert t.beats == 1
