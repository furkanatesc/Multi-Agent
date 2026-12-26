"""QueueWaiter: one ``LISTEN orchestra_queue`` connection per hub process (N7).

``PgQueue.enqueue`` issues ``NOTIFY orchestra_queue, '<node name>'``, which
listeners get when the enqueuing unit of work commits. The waiter sets that
node's ``asyncio.Event``; a long-polling ``POST /node/claim`` waits on it.

Why a thread, not psycopg's async connection: psycopg's async mode needs a
selector event loop, but uvicorn on Windows runs a ``ProactorEventLoop``. The
waiter therefore holds a *sync* psycopg connection in one daemon thread,
reads notifications with ``Connection.notifies(timeout=...)`` and hands them
to the app's loop with ``loop.call_soon_threadsafe``. That works unchanged on
Windows and Linux, with any event loop.

Failure handling: the waiter never raises into the app. A failed connect or a
dropped connection is logged (error class name only, never the DSN) and
retried after 1, 2, 4 ... at most 30 s. After each (re)connect it sets every
event, since notifications sent while it was away are lost. While
``connected`` is false, claims fall back to polling every ``POLL_SECONDS``.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator

import psycopg
from psycopg import sql
from sqlalchemy import URL, make_url

from src.core.logging import logger
from src.orchestra.adapters.postgres.queue import QUEUE_CHANNEL
from src.orchestra.core.types import NodeName

WAITER_APPLICATION_NAME = "orchestra-queue-waiter"
POLL_SECONDS = 2.0
MAX_BACKOFF_SECONDS = 30.0
_NOTIFY_TIMEOUT = 0.5  # how often the thread checks for stop()
_CONNECT_TIMEOUT = 5
_JOIN_TIMEOUT = 10.0


def backoff_delays() -> Iterator[float]:
    """1, 2, 4, 8, 16, then 30 s forever."""
    delay = 1.0
    while True:
        yield min(delay, MAX_BACKOFF_SECONDS)
        delay *= 2


def waiter_dsn(url: str | URL) -> str:
    """A plain libpq DSN from a SQLAlchemy URL (drops ``+psycopg``)."""
    parsed = make_url(url) if isinstance(url, str) else url
    return parsed.set(drivername="postgresql").render_as_string(hide_password=False)


class QueueWaiter:
    """Per-node wake-up events fed by ``LISTEN orchestra_queue``.

    `start`/`stop` run on the app's event loop; `event` must be called there
    too (the events belong to that loop).
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._events: dict[NodeName, asyncio.Event] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._connected = False
        self.connects = 0  # successful (re)connects, for tests and diagnostics

    @property
    def connected(self) -> bool:
        return self._connected

    def event(self, node: NodeName) -> asyncio.Event:
        found = self._events.get(node)
        if found is None:
            found = self._events[node] = asyncio.Event()
        return found

    async def start(self) -> None:
        if self._thread is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._stopping.clear()
        self._thread = threading.Thread(
            target=self._run, name=WAITER_APPLICATION_NAME, daemon=True
        )
        self._thread.start()

    async def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        self._stopping.set()
        await asyncio.to_thread(thread.join, _JOIN_TIMEOUT)
        self._thread = None
        self._connected = False

    # -- the listener thread ---------------------------------------------------

    def _run(self) -> None:
        delays = backoff_delays()
        while not self._stopping.is_set():
            try:
                with self._connect() as conn:
                    delays = backoff_delays()  # a good connection resets backoff
                    self._listen(conn)
            except Exception as exc:  # never crash: log, back off, retry
                logger.warning(
                    "orchestra.queue_waiter_disconnected", error=type(exc).__name__
                )
            finally:
                self._connected = False
            if not self._stopping.is_set():
                self._stopping.wait(next(delays))

    def _connect(self) -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=_CONNECT_TIMEOUT,
            application_name=WAITER_APPLICATION_NAME,
            # Detect a half-open connection (peer gone without a FIN).
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
        )

    def _listen(self, conn: psycopg.Connection[tuple[object, ...]]) -> None:
        conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(QUEUE_CHANNEL)))
        self._connected = True
        self.connects += 1
        logger.info("orchestra.queue_waiter_listening", connects=self.connects)
        self._dispatch(None)  # anything enqueued while away: let claimers look
        while not self._stopping.is_set():
            for notify in conn.notifies(timeout=_NOTIFY_TIMEOUT):
                self._dispatch(notify.payload)

    def _dispatch(self, node: NodeName | None) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._wake, node)
        except RuntimeError:  # the loop closed in between
            return

    def _wake(self, node: NodeName | None) -> None:
        """On the loop: set `node`'s event, or every event when None."""
        if node is None:
            for event in self._events.values():
                event.set()
            return
        found = self._events.get(node)
        if found is not None:
            found.set()
