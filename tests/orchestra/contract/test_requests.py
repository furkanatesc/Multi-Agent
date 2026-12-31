"""RequestRepository contract, plus Postgres-only optimistic concurrency tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, timedelta, timezone

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.orchestra.core import ports
from src.orchestra.core.types import (
    ConcurrentUpdate,
    DuplicateIdempotencyKey,
    OrchestraError,
    Plan,
    PlanStep,
    Policy,
    Reply,
    RequestKind,
    RequestStatus,
    StepCategory,
    Usage,
)
from tests.orchestra import T0, make_request
from tests.orchestra.contract.conftest import Adapters


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.requests, ports.RequestRepository)


def test_requests_by_idempotency_key_and_update_missing_raises(
    adapters: Adapters,
) -> None:
    repo = adapters.requests
    req = make_request()
    repo.add(req)
    assert repo.get("req-1") == req
    assert repo.by_idempotency_key("svc-a", "key-1") == req
    assert repo.by_idempotency_key("svc-a", "nope") is None
    assert repo.by_idempotency_key("svc-z", "key-1") is None  # scoped per sender
    done = make_request(status=RequestStatus.FAILED)
    repo.update(done)
    assert repo.list(RequestStatus.FAILED) == [done]
    assert repo.list(RequestStatus.QUEUED) == []
    with pytest.raises(KeyError):
        repo.update(make_request(id="missing"))


def test_contract_update_missing_raises_keyerror(adapters: Adapters) -> None:
    with pytest.raises(KeyError):
        adapters.requests.update(make_request(id="missing"))
    assert adapters.requests.get("missing") is None


def test_requests_reject_duplicate_id_and_key(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())
    with pytest.raises(ValueError):
        repo.add(make_request(idempotency_key="other"))
    with pytest.raises(DuplicateIdempotencyKey):
        repo.add(make_request(id="req-2"))
    # The repository stays usable after a rejected add.
    assert repo.list() == [make_request()]
    repo.add(make_request(id="req-3", idempotency_key="key-3"))
    assert repo.get("req-3") is not None


def test_requests_allow_same_key_from_different_senders(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())
    repo.add(make_request(id="req-2", from_service="svc-z"))
    assert repo.by_idempotency_key("svc-z", "key-1") is not None


def test_requests_replies(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())  # a reply belongs to a stored request
    reply = Reply(request_id="req-1", body="ok", usage=Usage(), created_at=T0)
    assert repo.get_reply("req-1") is None
    repo.add_reply(reply)
    assert repo.get_reply("req-1") == reply


def test_second_reply_is_rejected(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())
    first = Reply(request_id="req-1", body="ilk", usage=Usage(), created_at=T0)
    repo.add_reply(first)
    with pytest.raises(ValueError):
        repo.add_reply(replace(first, body="ikinci"))
    assert repo.get_reply("req-1") == first  # still usable, first reply kept


def test_reply_roundtrips_usage_and_ref(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())
    reply = Reply(
        request_id="req-1",
        body="Yanıt: ğüşıöçĞÜŞİÖÇ",
        usage=Usage(10, 20, 5, "model-x", 0.0425),
        created_at=T0,
        delivered_ref="orchestra/req-1",
    )
    repo.add_reply(reply)
    assert repo.get_reply("req-1") == reply


def test_turkish_text_roundtrip(adapters: Adapters) -> None:
    body = "Hasta kaydı güncellensin: ğüşıöçĞÜŞİÖÇ"
    adapters.requests.add(make_request(body=body, reason="şu an çalışmıyor"))
    got = adapters.requests.get("req-1")
    assert got is not None
    assert got.body == body
    assert got == make_request(body=body, reason="şu an çalışmıyor")


def test_plan_and_actions_roundtrip(adapters: Adapters) -> None:
    plan = Plan(
        request_id="req-1",
        steps=(
            PlanStep(StepCategory.EDIT, "src/kayıt.py", "alanı ekle"),
            PlanStep(StepCategory.RESTART, "systemctl restart lab"),
        ),
        risk_notes="Yeniden başlatma: ğüş",
        created_at=T0 + timedelta(minutes=1),
    )
    req = make_request(
        status=RequestStatus.AWAITING_APPROVAL,
        plan=plan,
        approved_actions=frozenset({1}),
    )
    adapters.requests.add(req)
    assert adapters.requests.get("req-1") == req
    updated = replace(req, approved_actions=frozenset({0, 1}))
    adapters.requests.update(updated)
    assert adapters.requests.get("req-1") == updated


def test_optional_fields_roundtrip(adapters: Adapters) -> None:
    istanbul = timezone(timedelta(hours=3))
    req = make_request(
        kind=RequestKind.HANDOFF,
        policy_snapshot=Policy.AUTOMATIC,
        parent_id="req-0",
        depth=2,
        deadline=(T0 + timedelta(hours=24)).astimezone(istanbul),
        created_at=T0.astimezone(istanbul),
        reason="action:0",
    )
    adapters.requests.add(req)
    assert adapters.requests.get("req-1") == req


def test_update_twice_after_one_read(adapters: Adapters) -> None:
    repo = adapters.requests
    repo.add(make_request())
    first = make_request(status=RequestStatus.PLANNING)
    repo.update(first)
    second = make_request(status=RequestStatus.RUNNING)
    repo.update(second)
    assert repo.get("req-1") == second
    assert repo.list() == [second]


# -- Postgres-only: optimistic concurrency -----------------------------------


def _seed(engine: Engine) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    with Session(engine) as s:
        PgRequests(s).add(make_request())
        s.commit()


@pytest.mark.integration
def test_concurrent_update_raises(pg_committing_engine: Engine) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    _seed(pg_committing_engine)
    with Session(pg_committing_engine) as s1, Session(pg_committing_engine) as s2:
        r1, r2 = PgRequests(s1), PgRequests(s2)
        seen1, seen2 = r1.get("req-1"), r2.get("req-1")
        assert seen1 is not None and seen2 is not None
        r1.update(replace(seen1, status=RequestStatus.PLANNING))
        s1.commit()
        with pytest.raises(ConcurrentUpdate) as exc:
            r2.update(replace(seen2, status=RequestStatus.REJECTED))
        assert str(exc.value) == "concurrent_update"
        s2.rollback()
    with Session(pg_committing_engine) as s:
        stored = PgRequests(s).get("req-1")
    assert stored is not None and stored.status is RequestStatus.PLANNING


@pytest.mark.integration
def test_datetimes_read_back_as_utc(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    istanbul = timezone(timedelta(hours=3))
    plan = Plan("req-1", (), "", T0.astimezone(istanbul))
    PgRequests(pg_session).add(
        make_request(created_at=T0.astimezone(istanbul), deadline=T0, plan=plan)
    )
    got = PgRequests(pg_session).get("req-1")
    assert got is not None and got.deadline is not None and got.plan is not None
    for value in (got.created_at, got.updated_at, got.deadline, got.plan.created_at):
        assert value.tzinfo is UTC


@pytest.mark.integration
def test_update_leaves_immutable_columns_alone(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    repo = PgRequests(pg_session)
    original = make_request()
    repo.add(original)
    tampered = make_request(
        idempotency_key="other",
        from_service="svc-x",
        to_service="svc-y",
        kind=RequestKind.CHANGE,
        created_at=T0 + timedelta(days=1),
        conversation_id="conv-x",
        parent_id="req-0",
        depth=3,
        status=RequestStatus.PLANNING,
    )
    repo.update(tampered)
    assert repo.get("req-1") == replace(original, status=RequestStatus.PLANNING)


@pytest.mark.integration
def test_update_never_read_raises_concurrent_update(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    PgRequests(pg_session).add(make_request())
    with pytest.raises(ConcurrentUpdate) as exc:
        PgRequests(pg_session).update(make_request(status=RequestStatus.PLANNING))
    assert str(exc.value) == "concurrent_update"


@pytest.mark.integration
def test_versions_remembered_from_list_and_key_lookup(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    PgRequests(pg_session).add(make_request())
    PgRequests(pg_session).add(make_request(id="req-2", idempotency_key="key-2"))
    via_list = PgRequests(pg_session)
    for req in via_list.list():
        via_list.update(replace(req, status=RequestStatus.PLANNING))
    via_key = PgRequests(pg_session)
    found = via_key.by_idempotency_key("svc-a", "key-1")
    assert found is not None
    via_key.update(replace(found, status=RequestStatus.RUNNING))
    assert [r.status for r in PgRequests(pg_session).list()] == [
        RequestStatus.RUNNING,
        RequestStatus.PLANNING,
    ]


@pytest.mark.integration
def test_concurrent_submit_replays_pg(pg_committing_engine: Engine) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    with Session(pg_committing_engine) as s1, Session(pg_committing_engine) as s2:
        PgRequests(s1).add(make_request())
        s1.commit()
        repo2 = PgRequests(s2)
        with pytest.raises(DuplicateIdempotencyKey):
            repo2.add(make_request(id="req-2"))
        # the savepoint keeps the outer transaction usable for the replay read
        found = repo2.by_idempotency_key("svc-a", "key-1")
        assert found is not None and found.id == "req-1"


@pytest.mark.integration
def test_add_reply_unknown_request_pg(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.requests import PgRequests

    repo = PgRequests(pg_session)
    reply = Reply(request_id="nope", body="x", usage=Usage(), created_at=T0)
    with pytest.raises(OrchestraError) as exc:
        repo.add_reply(reply)
    assert str(exc.value) == "unknown_request"
    assert repo.list() == []  # session still usable
