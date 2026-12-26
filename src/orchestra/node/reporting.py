"""Pure helpers behind the runner's hub reports: failure reasons, plan
validation and telling a stale claim from a refused report.

**Stale vs refused.** The hub maps every domain error to 409 (unknown ids to
404) and body validation to 422, so a 409 alone does not mean "the request
moved on without us". Only these count as stale (the claim is gone; nothing
more may be reported):

- the claim-misuse codes the core raises when the claim is no longer held:
  ``claim_lost``, ``plan_before_claim``, ``action_without_claim``,
  ``escalate_without_claim``, ``heartbeat_without_claim``;
- a status-transition refusal (``"<status> -> <target>"``) whose current
  status is no longer ``planning``/``running`` (someone else moved it, e.g.
  the reaper failed it as ``lease_expired``);
- 404 ``unknown_request``.

Every other refusal (``duplicate_plan_step``, ``invalid_step_index``, a 422,
``running -> attach_plan``, a ``retry`` that kept failing, ...) leaves the
request ours and claimed: the runner then reports
``fail("report_refused:<code>")`` instead of leaving it to the reaper.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.orchestra.core.types import PlanStep, StepCategory
from src.orchestra.node.ports import HubConflict, HubError, HubRefused

MAX_ERROR_LENGTH = 200  # the hub's FailIn.error limit
STALE_CODES = frozenset(
    {
        "claim_lost",
        "plan_before_claim",
        "action_without_claim",
        "escalate_without_claim",
        "heartbeat_without_claim",
    }
)
_HELD = ("planning ->", "running ->")


def failure_reason(head: str, denials: Sequence[tuple[str, str]] = ()) -> str:
    """`head` plus the gate's denials, cut to the hub's limit."""
    if denials:
        head += "; denied:" + ",".join(f"{tool}:{why}" for tool, why in denials)
    return head[:MAX_ERROR_LENGTH]


def is_stale(exc: HubError) -> bool:
    """True if `exc` says the claim is gone (see the module docstring)."""
    if isinstance(exc, HubConflict):
        code = exc.error
        if code in STALE_CODES:
            return True
        return " -> " in code and not code.startswith(_HELD)
    if isinstance(exc, HubRefused):
        return exc.status == 404 and exc.error == "unknown_request"
    return False


def refusal_code(exc: HubError) -> str | None:
    """The code of a refusal that leaves the request ours, else None (stale,
    unreachable or unauthorised: nothing more can be reported)."""
    if is_stale(exc):
        return None
    if isinstance(exc, HubConflict | HubRefused):
        return exc.error
    return None


class InvalidPlan(ValueError):  # noqa: N818
    """A returned plan the hub would refuse: empty target or unknown category."""


def clean_plan(steps: Sequence[PlanStep]) -> tuple[PlanStep, ...]:
    """`steps` with repeated (category, target) pairs dropped (first kept);
    InvalidPlan on an empty target or a category outside StepCategory."""
    seen: set[tuple[StepCategory, str]] = set()
    out: list[PlanStep] = []
    for step in steps:
        try:
            category = StepCategory(step.category)
        except ValueError:
            raise InvalidPlan("unknown_category") from None
        if not step.target.strip():
            raise InvalidPlan("empty_target")
        key = (category, step.target)
        if key in seen:
            continue
        seen.add(key)
        out.append(PlanStep(category, step.target, step.detail))
    return tuple(out)
