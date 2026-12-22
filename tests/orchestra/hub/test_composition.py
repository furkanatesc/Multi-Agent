"""Hub composition root: seeding, unit of work, sweeper, system adapters."""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import replace
from datetime import UTC, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from src.orchestra.adapters.memory import FixedClock, HashEmbedder
from src.orchestra.adapters.postgres.queue import PgQueue
from src.orchestra.adapters.postgres.registry import PgServiceRegistry
from src.orchestra.adapters.postgres.requests import PgRequests
from src.orchestra.adapters.postgres.trace import PgTrace
from src.orchestra.adapters.postgres.usage import PgUsageLedger
from src.orchestra.adapters.system import InboxApprovalChannel, SystemClock, UuidIds
from src.orchestra.core.memory import MemoryKind
from src.orchestra.core.service import OrchestrationService
from src.orchestra.core.types import (
    ConcurrentUpdate,
    Policy,
    RequestKind,
    RequestStatus,
    Usage,
)
from src.orchestra.hub.composition import Hub, SweepReport, build_hub
from src.orchestra.hub.config import ConfigError
from src.orchestra.hub.settings import HubSettings
from tests.orchestra import T0, make_request

integration = pytest.mark.integration

YAML = """\
schema_version: 1
nodes:
  - {name: node-1, os: linux}
services:
  - {name: svc-a, node: node-1, path: /srv/svc-a, policy: automatic}
  - {name: svc-b, node: node-1, path: /srv/svc-b, policy: automatic}
  - {name: svc-c, node: node-1, path: /srv/svc-c, policy: approved}
prices: {version: "test", models: {}}
"""


def _settings(tmp_path: Path, **overrides: object) -> HubSettings:
    path = tmp_path / "orchestra.yaml"
    path.write_text(YAML, encoding="utf-8")
    fields: dict[str, object] = {"CONFIG_PATH": path, "EMBEDDER": "hash"}
    fields.update(overrides)
    return HubSettings(_env_file=None, **fields)  # type: ignore[arg-type]


def _hub(engine: Engine, tmp_path: Path, clock: FixedClock | None = None) -> Hub:
    hub = build_hub(_settings(tmp_path), engine, clock=clock)
    hub.seed()
    return hub


def _submit(hub: Hub, key: str = "k1", body: str = "merhaba") -> str:
    with hub.unit_of_work() as uow:
        req = uow.orchestration.submit(
            from_service="svc-a",
            to_service="svc-b",
            kind=RequestKind.ASK,
            body=body,
            idempotency_key=key,
        )
    return req.id


# -- system adapters (no database) -------------------------------------------


def test_uuid_ids_format() -> None:
    a, b = UuidIds().new_id("req"), UuidIds().new_id("req")
    assert re.fullmatch(r"req_[0-9a-f]{32}", a)
    assert a != b


def test_system_clock_is_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is UTC


def test_inbox_channel_logs_ids_never_bodies(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    InboxApprovalChannel().notify_pending(make_request(body="gizli-hasta-notu"))
    assert "orchestra.pending" in caplog.text
    assert "req-1" in caplog.text
    assert "gizli-hasta-notu" not in caplog.text


# -- build_hub configuration errors (no database) ------------------------------

_NO_DB = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/none")


def test_build_hub_rejects_wrong_embed_dim(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="EMBED_DIM"):
        build_hub(_settings(tmp_path, EMBED_DIM=512), _NO_DB)


def test_build_hub_missing_config_raises(tmp_path: Path) -> None:
    settings = _settings(tmp_path, CONFIG_PATH=tmp_path / "missing.yaml")
    with pytest.raises(ConfigError, match="missing.yaml"):
        build_hub(settings, _NO_DB)


def test_build_hub_fastembed_missing_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "fastembed", None)
    with pytest.raises(ConfigError, match=r"fastembed not installed"):
        build_hub(_settings(tmp_path, EMBEDDER="fastembed"), _NO_DB)


def test_build_hub_hash_embedder(tmp_path: Path) -> None:
    hub = build_hub(_settings(tmp_path), _NO_DB)
    assert isinstance(hub.embedder, HashEmbedder)
    assert hub.embedder.dim == 384


# -- integration ----------------------------------------------------------------


@integration
def test_seed_keeps_row_inserted_after_its_read(
    pg_committing_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row toggled (or seeded) by someone else between the read and the
    insert is never overwritten."""
    hub = build_hub(_settings(tmp_path), pg_committing_engine)
    hub.seed()
    with Session(pg_committing_engine) as s:
        reg = PgServiceRegistry(s)
        svc = reg.get("svc-a")
        assert svc is not None
        reg.upsert(replace(svc, policy=Policy.APPROVED))
        s.commit()

    monkeypatch.setattr(PgServiceRegistry, "get", lambda self, name: None)  # stale
    report = hub.seed()

    assert "service:svc-a" not in report.inserted
    monkeypatch.undo()
    with Session(pg_committing_engine) as s:
        kept = PgServiceRegistry(s).get("svc-a")
        assert kept is not None
        assert kept.policy is Policy.APPROVED


def test_uow_requests_view_is_read_only() -> None:
    from src.orchestra.hub.composition import RequestReader, UnitOfWork

    assert UnitOfWork.__annotations__["requests"] in ("RequestReader", RequestReader)
    members = {m for m in vars(RequestReader) if not m.startswith("_")}
    assert members == {"get", "list", "get_reply", "by_idempotency_key"}


@integration
def test_seed_inserts_missing_only(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = build_hub(_settings(tmp_path), pg_committing_engine)
    first = hub.seed()
    assert first.inserted == [
        "node:node-1",
        "service:svc-a",
        "service:svc-b",
        "service:svc-c",
    ]
    assert first.drifted == []

    with Session(pg_committing_engine) as s:
        reg = PgServiceRegistry(s)
        svc = reg.get("svc-a")
        assert svc is not None
        reg.upsert(replace(svc, policy=Policy.APPROVED))  # dashboard toggle
        s.commit()

    second = hub.seed()
    assert second.inserted == []
    assert second.drifted == ["service:svc-a"]
    with Session(pg_committing_engine) as s:
        kept = PgServiceRegistry(s).get("svc-a")
        assert kept is not None
        assert kept.policy is Policy.APPROVED


@integration
def test_uow_commits_submit_with_trace(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)
    req_id = _submit(hub, body="ğüşıöçĞÜŞİÖÇ")

    with Session(pg_committing_engine) as s:
        stored = PgRequests(s).get(req_id)
        assert stored is not None
        assert stored.status is RequestStatus.QUEUED
        assert stored.body == "ğüşıöçĞÜŞİÖÇ"
        types = [e.type for e in PgTrace(s).list(req_id)]
        assert "request.submitted" in types


@integration
def test_uow_exposes_memory_and_trace(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)
    with hub.unit_of_work() as uow:
        assert uow.memory.ingest("svc-a", MemoryKind.DOC, "README.md", "randevu") == 1
        hits = uow.memory.search("randevu", service="svc-a")
        assert [h.chunk.source_ref for h in hits] == ["README.md"]
        assert isinstance(uow.trace, PgTrace)


@integration
def test_each_uow_gets_fresh_adapters(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)
    # Two write UoWs cannot nest in one thread (the second waits on the
    # first's trace lock), so pair the write path with read-only ones.
    with hub.unit_of_work() as first, hub.read_only() as second:
        assert first.requests is not second.requests
        assert first.trace is not second.trace
    with hub.read_only() as first, hub.read_only() as second:
        assert first.requests is not second.requests


@integration
def test_uow_rolls_back_everything_on_error(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)
    seen: list[str] = []
    with pytest.raises(RuntimeError, match="boom"), hub.unit_of_work() as uow:
        req = uow.orchestration.submit(
            from_service="svc-a",
            to_service="svc-b",
            kind=RequestKind.ASK,
            body="merhaba",
            idempotency_key="k1",
        )
        seen.append(req.id)
        raise RuntimeError("boom")

    with Session(pg_committing_engine) as s:
        assert PgRequests(s).get(seen[0]) is None
        assert PgTrace(s).list(seen[0]) == []
        assert PgQueue(s).claim("node-1", T0) is None


@integration
def test_complete_is_atomic(
    pg_committing_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)
    req_id = _submit(hub)
    with hub.unit_of_work() as uow:
        claimed = uow.orchestration.claim("node-1")
        assert claimed is not None and claimed.status is RequestStatus.RUNNING

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("ledger down")

    monkeypatch.setattr(PgUsageLedger, "record", broken)
    with pytest.raises(RuntimeError, match="ledger down"), hub.unit_of_work() as uow:
        uow.orchestration.complete(req_id, "cevap", Usage(input_tokens=10))

    with hub.unit_of_work() as uow:
        stored = uow.requests.get(req_id)
        assert stored is not None
        assert stored.status is RequestStatus.RUNNING
        assert uow.requests.get_reply(req_id) is None
        uow.orchestration.heartbeat(req_id)  # the claim is still held


@integration
def test_sweep_fails_stalled_and_expires_overdue(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    clock = FixedClock(T0)
    hub = _hub(pg_committing_engine, tmp_path, clock=clock)
    running_id = _submit(hub, key="k1")
    with hub.unit_of_work() as uow:
        assert uow.orchestration.claim("node-1") is not None
    queued_id = _submit(hub, key="k2")

    assert hub.sweep() == SweepReport(expired=0, failed=0)
    clock.advance(timedelta(hours=25))
    assert hub.sweep() == SweepReport(expired=1, failed=1)

    with Session(pg_committing_engine) as s:
        reqs = PgRequests(s)
        failed, expired = reqs.get(running_id), reqs.get(queued_id)
        assert failed is not None and failed.status is RequestStatus.FAILED
        assert failed.reason == "lease_expired"
        assert expired is not None and expired.status is RequestStatus.EXPIRED


@integration
def test_sweep_logs_concurrent_update(
    pg_committing_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)

    clock = FixedClock(T0)
    hub = _hub(pg_committing_engine, tmp_path, clock=clock)
    with hub.unit_of_work() as uow:
        req = uow.orchestration.submit(
            from_service="svc-a",
            to_service="svc-c",
            kind=RequestKind.CHANGE,
            body="degistir",
            idempotency_key="k1",
        )
    with hub.unit_of_work() as uow:
        assert uow.orchestration.claim("node-1") is not None  # PLANNING
        uow.orchestration.attach_plan(req.id, [], "none")
    queued_id = _submit(hub, key="k2")
    clock.advance(timedelta(hours=25))
    expired_first: list[int] = []
    real_expire = OrchestrationService.expire_overdue

    def expire_then_count(self: OrchestrationService) -> list[object]:
        out = real_expire(self)
        expired_first.append(len(out))
        return list(out)

    def lost(self: OrchestrationService) -> list[object]:
        raise ConcurrentUpdate("req_x")  # another hub won, after the expiry wrote

    monkeypatch.setattr(OrchestrationService, "expire_overdue", expire_then_count)
    monkeypatch.setattr(OrchestrationService, "reap_stalled", lost)
    assert hub.sweep() == SweepReport(expired=0, failed=0)

    assert expired_first == [2]  # the expiry did write before the conflict
    with Session(pg_committing_engine) as s:
        reqs = PgRequests(s)
        awaiting, queued = reqs.get(req.id), reqs.get(queued_id)
        assert awaiting is not None
        assert awaiting.status is RequestStatus.AWAITING_APPROVAL
        assert queued is not None and queued.status is RequestStatus.QUEUED


@integration
def test_sweep_propagates_other_errors(
    pg_committing_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(pg_committing_engine, tmp_path)

    def broken(self: OrchestrationService) -> list[object]:
        raise RuntimeError("db gone")

    monkeypatch.setattr(OrchestrationService, "reap_stalled", broken)
    with pytest.raises(RuntimeError, match="db gone"):
        hub.sweep()
