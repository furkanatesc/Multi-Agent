"""Orchestra tests."""

from datetime import UTC, datetime
from typing import Any

from src.orchestra.core.types import Policy, Request, RequestKind, RequestStatus

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def make_request(**overrides: Any) -> Request:
    """Build a Request with fixed datetimes; keyword overrides replace fields."""
    fields: dict[str, Any] = {
        "id": "req-1",
        "idempotency_key": "key-1",
        "from_service": "svc-a",
        "to_service": "svc-b",
        "kind": RequestKind.ASK,
        "body": "hello",
        "status": RequestStatus.QUEUED,
        "policy_snapshot": Policy.APPROVED,
        "conversation_id": "conv-1",
        "created_at": T0,
        "updated_at": T0,
    }
    fields.update(overrides)
    return Request(**fields)
