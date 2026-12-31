"""Keeps a claimed request's lease alive from a background thread.

Used as a context manager around anything that holds a claim for a while
(the run itself, or waiting for the service lock). The thread beats every
`interval` seconds and always stops when the block exits, exceptions
included. A 409 or 4xx answer means the claim is gone (reaped, or no longer
running): ``lost`` turns True and the thread ends. Two exceptions are
transient and only logged, the next beat tries again: an unreachable hub, and
a 409 ``retry`` (the hub rolled back a serialization failure or lock timeout
and the transport's own retries ran out); the lease is kept.
"""

from __future__ import annotations

import threading
from types import TracebackType

from src.core.logging import logger
from src.orchestra.node.ports import HubConflict, HubRefused, NodeTransport

RETRY_CODE = "retry"  # the hub's 409 code for a rolled-back, repeatable call


class LeaseKeeper:
    def __init__(self, transport: NodeTransport, request_id: str, interval: float):
        self._transport = transport
        self._request_id = request_id
        self._interval = interval
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"orchestra-lease-{request_id}", daemon=True
        )

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def __enter__(self) -> LeaseKeeper:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._transport.lease(self._request_id)
            except HubConflict as exc:
                if exc.error == RETRY_CODE:  # transient: keep the lease
                    logger.warning(
                        "orchestra.node_lease_failed",
                        request_id=self._request_id,
                        error="retry",
                    )
                    continue
                self._lose(exc)
                return
            except HubRefused as exc:
                self._lose(exc)
                return
            except Exception as exc:
                logger.warning(
                    "orchestra.node_lease_failed",
                    request_id=self._request_id,
                    error=type(exc).__name__,
                )

    def _lose(self, exc: Exception) -> None:
        logger.warning(
            "orchestra.node_lease_lost",
            request_id=self._request_id,
            error=type(exc).__name__,
        )
        self._lost.set()
