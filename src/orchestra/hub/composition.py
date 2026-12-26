"""Composition root: wires the core to the Postgres adapters.

One unit of work is one SQLAlchemy Session transaction per service call: it
commits on a clean exit and rolls back as a whole on any exception. Adapters
are built fresh for every unit of work (PgRequests remembers the row
versions its own unit of work read).

Two kinds of unit of work, one lock order:

- ``Hub.unit_of_work()`` is the write path (the default). Its first lock is
  the trace's transaction-scoped advisory lock ``TRACE_APPEND_LOCK``, taken
  before any row lock, so hub writers always lock "trace lock, then rows" and
  can never deadlock each other. Every write goes through it, tracing or not.
- ``Hub.read_only()`` runs ``SET TRANSACTION READ ONLY`` and takes no lock, so
  GETs, memory search and the WebSocket poll never queue behind writers; a
  write in it fails instead of breaking the lock order.

Both set ``lock_timeout`` (``LOCK_TIMEOUT``), so one stuck writer cannot stall
every other; the API answers the resulting ``LockNotAvailable`` with 409
``retry``. The hub's engine comes from :func:`hub_engine`, which hides SQL
parameters (request bodies) from DB error text and logs.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import URL, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from src.core.logging import logger
from src.orchestra.adapters.embed import FastEmbedEmbedder
from src.orchestra.adapters.memory import HashEmbedder
from src.orchestra.adapters.postgres.agent_sessions import PgAgentSessions
from src.orchestra.adapters.postgres.approvals import PgApprovals
from src.orchestra.adapters.postgres.knowledge import PgKnowledge
from src.orchestra.adapters.postgres.memory_store import PgMemoryStore
from src.orchestra.adapters.postgres.models import EMBED_DIM
from src.orchestra.adapters.postgres.queue import PgQueue
from src.orchestra.adapters.postgres.registry import (
    PgServiceRegistry,
    insert_missing_node,
    insert_missing_service,
)
from src.orchestra.adapters.postgres.requests import PgRequests
from src.orchestra.adapters.postgres.trace import TRACE_APPEND_LOCK, PgTrace
from src.orchestra.adapters.postgres.usage import PgUsageLedger
from src.orchestra.adapters.redaction import RuleRedactor
from src.orchestra.adapters.system import InboxApprovalChannel, SystemClock, UuidIds
from src.orchestra.core.memory import Embedder, MemoryService
from src.orchestra.core.ports import Clock
from src.orchestra.core.service import OrchestrationService
from src.orchestra.core.types import (
    ConcurrentUpdate,
    Node,
    Reply,
    Request,
    RequestId,
    RequestStatus,
    Service,
    ServiceName,
)
from src.orchestra.core.usage import Budget, PriceTable
from src.orchestra.hub.config import (
    ConfigError,
    HubConfigView,
    OrchestraConfig,
    load_config,
    to_domain,
)
from src.orchestra.hub.queries import HubQueries
from src.orchestra.hub.settings import HubSettings

# Bounds every lock wait in a hub unit of work (trace lock and row locks).
LOCK_TIMEOUT = "5s"
_SET_LOCK_TIMEOUT = text("SELECT set_config('lock_timeout', :timeout, true)")
_TRACE_LOCK = text("SELECT pg_advisory_xact_lock(:key)")
_READ_ONLY = text("SET TRANSACTION READ ONLY")


def db_error_name(exc: DBAPIError) -> str:
    """The driver error's class name: safe to log (no SQL, no parameters)."""
    return type(exc.orig if exc.orig is not None else exc).__name__


@dataclass(frozen=True)
class SeedReport:
    """Entries are ``node:<name>`` or ``service:<name>``."""

    inserted: list[str] = field(default_factory=list)
    drifted: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SweepReport:
    expired: int
    failed: int


class RequestReader(Protocol):
    """Read-only view of the unit of work's request repository: only
    OrchestrationService writes requests (every write is traced)."""

    def get(self, id: RequestId) -> Request | None: ...  # noqa: A002
    def list(self, status: RequestStatus | None = None) -> list[Request]: ...
    def get_reply(self, id: RequestId) -> Reply | None: ...  # noqa: A002
    def by_idempotency_key(
        self, from_service: ServiceName, key: str
    ) -> Request | None: ...


@dataclass(frozen=True)
class UnitOfWork:
    """Everything here shares one Session; do not keep it past the block."""

    orchestration: OrchestrationService
    memory: MemoryService
    trace: PgTrace
    requests: RequestReader  # the same PgRequests instance the service uses
    # Writes only the operator's policy/memory toggle (PATCH /services), traced.
    registry: PgServiceRegistry
    queries: HubQueries  # read-only lists and dashboard aggregates
    sessions: PgAgentSessions  # nodes' agent sessions (and resume refs)


class Hub:
    """Built once per process by `build_hub`; opens units of work."""

    def __init__(
        self,
        *,
        engine: Engine,
        settings: HubSettings,
        config: OrchestraConfig,
        embedder: Embedder,
        clock: Clock,
    ) -> None:
        nodes, services, budgets, prices, redactor = to_domain(config)
        self.engine = engine
        self.settings = settings
        self.config = config
        self.config_view = HubConfigView(config)
        self.embedder = embedder
        self.clock = clock
        self.nodes: list[Node] = nodes
        self.services: list[Service] = services
        self.budgets: Mapping[ServiceName, Budget] = budgets
        self.prices: PriceTable = prices
        self.redactor: RuleRedactor = redactor
        self._ids = UuidIds()
        self._approvals = InboxApprovalChannel()

    def seed(self) -> SeedReport:
        """Insert missing nodes and services; never overwrite (R3).

        Inserts use ON CONFLICT DO NOTHING, so a row written by a concurrent
        seeder or dashboard toggle is kept, even after this method read it.

        Existing rows that differ from the YAML are reported as drifted: the
        dashboard owns policy and memory toggles after the first seed.
        """
        report = SeedReport()
        with Session(self.engine) as session, session.begin():
            registry = PgServiceRegistry(session)
            for node in self.nodes:
                if insert_missing_node(session, node):
                    report.inserted.append(f"node:{node.name}")
                    continue
                stored_node = registry.get_node(node.name)
                if stored_node is not None and (
                    stored_node.os,
                    stored_node.billing,
                ) != (
                    node.os,
                    node.billing,
                ):
                    report.drifted.append(f"node:{node.name}")
            for service in self.services:
                if insert_missing_service(session, service):
                    report.inserted.append(f"service:{service.name}")
                    continue
                stored = registry.get(service.name)
                if stored is not None and stored != service:
                    report.drifted.append(f"service:{service.name}")
        for entry in report.drifted:
            logger.warning("orchestra.seed_drift", entry=entry)
        logger.info("orchestra.seeded", inserted=len(report.inserted))
        return report

    @contextmanager
    def unit_of_work(self) -> Iterator[UnitOfWork]:
        """The write path: takes the trace lock before anything else.

        PgTrace.append takes the same lock again; within one transaction
        that is re-entrant and harmless.
        """
        with Session(self.engine) as session, session.begin():
            session.execute(_SET_LOCK_TIMEOUT, {"timeout": LOCK_TIMEOUT})
            session.execute(_TRACE_LOCK, {"key": TRACE_APPEND_LOCK})
            yield self._compose(session)

    @contextmanager
    def read_only(self) -> Iterator[UnitOfWork]:
        """The read path: READ ONLY, no trace lock; any write fails."""
        with Session(self.engine) as session, session.begin():
            session.execute(_READ_ONLY)  # must be the transaction's first statement
            session.execute(_SET_LOCK_TIMEOUT, {"timeout": LOCK_TIMEOUT})
            yield self._compose(session)

    def _compose(self, session: Session) -> UnitOfWork:
        registry = PgServiceRegistry(session)
        requests = PgRequests(session)
        trace = PgTrace(session)
        orchestration = OrchestrationService(
            registry=registry,
            requests=requests,
            approval_store=PgApprovals(session),
            queue=PgQueue(session),
            trace=trace,
            approvals=self._approvals,
            knowledge=PgKnowledge(session),
            ledger=PgUsageLedger(session),
            prices=self.prices,
            budgets=self.budgets,
            clock=self.clock,
            ids=self._ids,
        )
        memory = MemoryService(
            registry=registry,
            store=PgMemoryStore(session, self.embedder.dim),
            embedder=self.embedder,
            redactor=self.redactor,
            trace=trace,
            clock=self.clock,
            ids=self._ids,
        )
        return UnitOfWork(
            orchestration=orchestration,
            memory=memory,
            trace=trace,
            requests=requests,
            registry=registry,
            queries=HubQueries(session),
            sessions=PgAgentSessions(session),
        )

    def sweep(self) -> SweepReport:
        """Expire overdue and fail stalled requests in one unit of work.

        A ConcurrentUpdate means another hub process won; it is logged and
        the whole sweep is rolled back. A database error (a lock timeout, a
        deadlock, a dropped connection) also rolls it back and is logged as a
        warning with the driver error's class name only: its text could carry
        SQL parameters. Other errors propagate.
        """
        try:
            with self.unit_of_work() as uow:
                expired = uow.orchestration.expire_overdue()
                failed = uow.orchestration.reap_stalled()
        except ConcurrentUpdate:
            logger.warning("orchestra.sweep_conflict")
            return SweepReport(expired=0, failed=0)
        except DBAPIError as exc:
            logger.warning("orchestra.sweep_db_error", error=db_error_name(exc))
            return SweepReport(expired=0, failed=0)
        report = SweepReport(expired=len(expired), failed=len(failed))
        if report.expired or report.failed:
            logger.info("orchestra.swept", expired=report.expired, failed=report.failed)
        return report


def _build_embedder(settings: HubSettings) -> Embedder:
    if settings.EMBEDDER == "hash":
        return HashEmbedder(settings.EMBED_DIM)
    return FastEmbedEmbedder(settings.EMBED_MODEL, settings.EMBED_DIM)


def hub_engine(url: str | URL, **kwargs: Any) -> Engine:
    """The hub's own engine. ``hide_parameters`` keeps SQL parameters, such as
    request bodies, out of DB error messages and so out of every log."""
    return create_engine(url, pool_pre_ping=True, hide_parameters=True, **kwargs)


def build_hub(
    settings: HubSettings, engine: Engine, *, clock: Clock | None = None
) -> Hub:
    """Load the config and build the hub; ConfigError if it must not start.

    `clock` is for tests; the default is SystemClock.
    """
    config = load_config(settings.CONFIG_PATH)
    if settings.EMBED_DIM != EMBED_DIM:
        raise ConfigError(
            f"EMBED_DIM is {settings.EMBED_DIM}, but migration 003_orchestra "
            f"stores vector({EMBED_DIM})"
        )
    return Hub(
        engine=engine,
        settings=settings,
        config=config,
        embedder=_build_embedder(settings),
        clock=clock or SystemClock(),
    )
