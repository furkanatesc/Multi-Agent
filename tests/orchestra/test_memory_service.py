"""MemoryService, chunking and the in-memory memory adapters."""

import math

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
    HashEmbedder,
    InMemoryMemoryStore,
    InMemoryRegistry,
    InMemoryTrace,
    SequentialIds,
)
from src.orchestra.adapters.redaction import RuleRedactor
from src.orchestra.core.memory import (
    Embedder,
    MemoryKind,
    MemoryService,
    MemoryStore,
    chunk_text,
)
from src.orchestra.core.types import (
    Contract,
    ContractStatus,
    DecisionRecord,
    MemoryScope,
    Reply,
    Service,
    UnknownService,
    Usage,
)
from tests.orchestra import T0, make_request


class Rig:
    def __init__(self) -> None:
        self.registry = InMemoryRegistry()
        for name, scope in (
            ("alpha", MemoryScope.INCLUDE),
            ("beta", MemoryScope.INCLUDE),
            ("secret", MemoryScope.EXCLUDE),
        ):
            self.registry.upsert(Service(name=name, node="n1", path="/x", memory=scope))
        self.store = InMemoryMemoryStore()
        self.trace = InMemoryTrace()
        self.svc = MemoryService(
            registry=self.registry,
            store=self.store,
            embedder=HashEmbedder(),
            redactor=RuleRedactor(),
            trace=self.trace,
            clock=FixedClock(T0),
            ids=SequentialIds(),
        )


def texts(rig: Rig) -> list[str]:
    return [h.chunk.text for h in rig.store.search(_vec("x"), k=100, service=None)]


def _vec(text: str) -> tuple[float, ...]:
    return HashEmbedder().embed([text])[0]


def test_ports_conformance() -> None:
    assert isinstance(HashEmbedder(), Embedder)
    assert isinstance(InMemoryMemoryStore(), MemoryStore)


def test_ingest_redacts_before_store() -> None:
    rig = Rig()
    n = rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "hasta 10000000146 geldi")
    assert n == 1
    stored = texts(rig)
    assert stored == ["hasta [TCKN] geldi"]
    assert "10000000146" not in stored[0]
    ev = rig.trace.list("d1")[0]
    assert ev.type == "memory.ingested"
    assert ev.payload == {
        "service": "alpha",
        "kind": "doc",
        "source_ref": "d1",
        "chunks": 1,
        "redactions": 1,
    }
    assert ev.subject_ids == ("alpha", "d1")


def test_excluded_service_never_stored() -> None:
    rig = Rig()
    assert rig.svc.ingest("secret", MemoryKind.DOC, "d1", "gizli") == 0
    assert texts(rig) == []
    ev = rig.trace.list()[0]
    assert ev.type == "memory.skipped"
    assert ev.payload == {
        "service": "secret",
        "kind": "doc",
        "source_ref": "d1",
        "reason": "excluded",
    }


def test_unknown_service_raises() -> None:
    with pytest.raises(UnknownService):
        Rig().svc.ingest("nope", MemoryKind.DOC, "d1", "x")


def test_chunk_ids_from_generator() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "bir")
    hit = rig.store.search(_vec("bir"), k=1, service=None)[0]
    assert hit.chunk.id == "mem-1"
    assert hit.chunk.created_at == T0


def test_reingest_replaces_source() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "eski metin")
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "yeni metin")
    assert texts(rig) == ["yeni metin"]


def test_search_filters_by_service_and_orders_by_score() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "kedi köpek kuş")
    rig.svc.ingest("alpha", MemoryKind.DOC, "d2", "araba uçak gemi")
    rig.svc.ingest("beta", MemoryKind.DOC, "d3", "kedi köpek kuş")
    hits = rig.svc.search("kedi köpek")
    assert len(hits) == 3
    assert hits[0].score >= hits[1].score >= hits[2].score
    assert hits[2].chunk.source_ref == "d2"
    # tie between alpha/d1 and beta/d3 breaks on (service, ...) ascending
    assert [h.chunk.service for h in hits[:2]] == ["alpha", "beta"]
    only_beta = rig.svc.search("kedi", service="beta")
    assert [h.chunk.source_ref for h in only_beta] == ["d3"]
    assert len(rig.svc.search("kedi", k=1)) == 1


def test_search_filters_by_kind() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "kedi")
    rig.svc.ingest("alpha", MemoryKind.DECISION, "x1", "kedi")
    hits = rig.svc.search("kedi", kind=MemoryKind.DECISION)
    assert [h.chunk.source_ref for h in hits] == ["x1"]


def test_search_redacts_query() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "hasta [TCKN] geldi")
    hits = rig.svc.search("hasta 10000000146 geldi")
    assert hits[0].score == pytest.approx(1.0)


def test_chunk_text_boundaries() -> None:
    text = "".join("a" * 98 + "\n\n" for _ in range(25))
    assert len(text) == 2500
    chunks = chunk_text(text)
    assert len(chunks) == 3
    assert all(len(c) <= 1000 for c in chunks)
    assert chunks[0][-150:] == chunks[1][:150]
    assert chunks[1][-150:] == chunks[2][:150]
    assert chunks[0].endswith("\n\n")


def test_chunk_text_edges() -> None:
    assert chunk_text("") == []
    assert chunk_text("kısa") == ["kısa"]
    hard = chunk_text("x" * 1500)
    assert [len(c) for c in hard] == [1000, 650]
    nl = chunk_text(("b" * 99 + "\n") * 15)
    assert nl[0].endswith("\n") and len(nl[0]) <= 1000


def test_ingest_reply_stores_q_and_a_under_target() -> None:
    rig = Rig()
    req = make_request(id="r1", from_service="alpha", to_service="beta", body="Soru?")
    reply = Reply(request_id="r1", body="Cevap.", usage=Usage(), created_at=T0)
    assert rig.svc.ingest_reply(req, reply) == 1
    hit = rig.store.search(_vec("Soru"), k=1, service=None)[0]
    assert hit.chunk.service == "beta"
    assert hit.chunk.kind is MemoryKind.REPLY
    assert hit.chunk.source_ref == "r1"
    assert hit.chunk.text == "Q: Soru?\n\nA: Cevap."


def test_ingest_decision() -> None:
    rig = Rig()
    d = DecisionRecord(id="dec1", scope="s", text="karar", source="r1", created_at=T0)
    assert rig.svc.ingest_decision(d, "alpha") == 1
    hit = rig.store.search(_vec("karar"), k=1, service=None)[0]
    assert (hit.chunk.kind, hit.chunk.source_ref) == (MemoryKind.DECISION, "dec1")


def test_ingest_contract_one_copy_per_party() -> None:
    rig = Rig()
    c = Contract(
        id="c1",
        name="api",
        parties=("alpha", "beta"),
        text="sözleşme metni",
        version=1,
        status=ContractStatus.AGREED,
        endorsed_by=frozenset(),
        source_request_ids=(),
        created_at=T0,
    )
    assert rig.svc.ingest_contract(c) == 2
    hits = rig.store.search(_vec("sözleşme"), k=10, service=None)
    assert sorted(h.chunk.service for h in hits) == ["alpha", "beta"]


def test_hash_embedder() -> None:
    e = HashEmbedder(384)
    assert e.dim == 384
    a, b = e.embed(["merhaba dünya", "merhaba dünya"])
    assert a == b
    assert len(a) == 384
    assert math.sqrt(sum(x * x for x in a)) == pytest.approx(1.0)
    assert e.embed([""])[0] == tuple([0.0] * 384)


def test_store_rejects_wrong_dim() -> None:
    store = InMemoryMemoryStore(dim=4)
    with pytest.raises(ValueError):
        store.search((1.0, 0.0), k=1, service=None)
    assert store.search((1.0, 0.0, 0.0, 0.0), k=1, service=None) == []
    with pytest.raises(ValueError):
        store.replace_source("alpha", MemoryKind.DOC, "d1", [], [(1.0,)])


def _reply(rig: Rig, frm: str, to: str) -> int:
    req = make_request(id="r9", from_service=frm, to_service=to, body="Soru?")
    reply = Reply(request_id="r9", body="Cevap.", usage=Usage(), created_at=T0)
    return rig.svc.ingest_reply(req, reply)


def test_ingest_reply_skipped_if_either_side_excluded() -> None:
    rig = Rig()
    assert _reply(rig, "secret", "alpha") == 0
    assert _reply(rig, "alpha", "secret") == 0
    assert texts(rig) == []
    events = rig.trace.list()
    assert [e.type for e in events] == ["memory.skipped", "memory.skipped"]
    assert all(e.payload["reason"] == "excluded" for e in events)


def test_ingest_contract_validates_all_parties_first() -> None:
    rig = Rig()
    c = Contract(
        id="c1",
        name="api",
        parties=("alpha", "ghost"),
        text="metin",
        version=1,
        status=ContractStatus.AGREED,
        endorsed_by=frozenset(),
        source_request_ids=(),
        created_at=T0,
    )
    with pytest.raises(UnknownService):
        rig.svc.ingest_contract(c)
    assert texts(rig) == []
    assert rig.trace.list() == []


def test_search_k_must_be_positive() -> None:
    rig = Rig()
    with pytest.raises(ValueError):
        rig.svc.search("x", k=0)
    with pytest.raises(ValueError):
        rig.store.search(_vec("x"), k=0, service=None)


def test_forget_service_purges_and_traces() -> None:
    rig = Rig()
    rig.svc.ingest("alpha", MemoryKind.DOC, "d1", "bir")
    rig.svc.ingest("alpha", MemoryKind.DOC, "d2", "iki")
    rig.svc.ingest("beta", MemoryKind.DOC, "d3", "üç")
    assert rig.svc.forget_service("alpha") == 2
    assert [
        h.chunk.service for h in rig.store.search(_vec("x"), k=9, service=None)
    ] == ["beta"]
    ev = rig.trace.list("alpha")[-1]
    assert ev.type == "memory.purged"
    assert ev.payload == {"service": "alpha", "chunks": 2}
    assert rig.svc.forget_service("alpha") == 0


def _contract(parties: tuple[str, ...]) -> Contract:
    return Contract(
        id="c2",
        name="api",
        parties=parties,
        text="sözleşme metni",
        version=1,
        status=ContractStatus.AGREED,
        endorsed_by=frozenset(),
        source_request_ids=(),
        created_at=T0,
    )


def test_ingest_contract_stores_nothing_if_any_party_excluded() -> None:
    """Same rule as replies: one excluded party keeps the text out of memory."""
    rig = Rig()
    assert rig.svc.ingest_contract(_contract(("alpha", "beta", "secret"))) == 0
    assert texts(rig) == []
    events = rig.trace.list()
    assert [e.type for e in events] == ["memory.skipped"] * 3
    assert [e.payload["service"] for e in events] == ["alpha", "beta", "secret"]
    assert all(e.payload["reason"] == "excluded" for e in events)
