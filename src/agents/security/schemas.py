"""Pydantic schemas for the Security agent.

Two layers, by design:

* :class:`SecurityScan` is the **LLM-facing** structured-output contract — the
  model returns a summary plus a list of :class:`SecurityFinding`. It is *not*
  trusted to compute the gate-critical score.
* :class:`SecurityReport` is the **final** result the agent assembles: its
  ``score`` and ``has_critical`` are computed deterministically from the
  findings via ``owasp_rules`` (see ``agents/security/agent.py``), so the
  ``security_gate`` decision never depends on LLM arithmetic.

``Severity`` is reused from ``owasp_rules`` and the category ids from
``catalogs`` so the agent, the scorer, and the schema agree on the allowed
values (single source of truth). Findings carry a catalog-neutral
``category_id`` (an OWASP Mobile ``M9``, an OWASP ``A03``, a ``CWE-78``…);
:func:`scan_model_for` builds the LLM-facing schema per catalog so the model can
only emit that catalog's ids. The LLM-facing :class:`ScanFinding` has **no**
``catalog`` field (a stray one from the model is ignored): the agent stamps the
catalog itself when it builds the final :class:`SecurityFinding`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal, Optional

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    create_model,
    model_validator,
)

from src.agents.security.catalogs import CATALOGS
from src.agents.security.owasp_rules import Severity
from src.profiles.types import CatalogId

# ``owasp_id`` is the pre-S9 key; the (byte-identical) mobile prompt still names
# it, so it stays accepted as an input alias of ``category_id``.
_CATEGORY_ALIASES = AliasChoices("category_id", "owasp_id")
_CATEGORY_DESCRIPTION = (
    "Category id from the profile's security catalog, e.g. 'M9', 'A03', 'CWE-78'."
)


class _Schema(BaseModel):
    """Base config: ignore unexpected LLM fields rather than hard-failing."""

    model_config = ConfigDict(extra="ignore")


class ScanFinding(_Schema):
    """LLM-facing security finding: no ``catalog`` (the agent assigns it)."""

    category_id: str = Field(
        validation_alias=_CATEGORY_ALIASES, description=_CATEGORY_DESCRIPTION
    )
    title: str = Field(description="Short finding title.")
    severity: Severity = Field(description="One of: critical, high, medium, low, info.")
    file: str = Field(description="Relative path of the affected file.")
    line: Optional[int] = Field(
        default=None, description="1-based line number, if known."
    )
    description: str = Field(description="What the issue is and why it is a risk.")
    recommendation: Optional[str] = Field(
        default=None, description="Concrete remediation guidance."
    )

    @model_validator(mode="after")
    def _category_known(self) -> "ScanFinding":
        """Reject ids that belong to no known catalog."""
        if not any(self.category_id in c.categories for c in CATALOGS.values()):
            raise ValueError(
                f"'{self.category_id}' is not a category of any known catalog"
            )
        return self


class SecurityFinding(ScanFinding):
    """A finding in the final report, tagged with the catalog it belongs to."""

    catalog: Optional[CatalogId] = Field(
        default=None,
        description="Catalog the category belongs to (set by the agent).",
    )

    @model_validator(mode="after")
    def _category_in_catalog(self) -> "SecurityFinding":
        """Reject ids outside ``catalog`` (when set)."""
        if self.catalog and self.category_id not in CATALOGS[self.catalog].categories:
            raise ValueError(
                f"'{self.category_id}' is not a category of {self.catalog}"
            )
        return self


class SecurityScan(_Schema):
    """LLM-facing structured output: a summary plus all findings."""

    summary: str = Field(
        description="One-paragraph summary of the code's security posture."
    )
    findings: list[ScanFinding] = Field(
        default_factory=list,
        description="Every finding; an empty list means no issues were found.",
    )


class SecurityReport(_Schema):
    """Final report — ``score`` and ``has_critical`` are computed, not LLM-emitted."""

    score: int = Field(ge=0, le=100, description="0-100 security score (computed).")
    has_critical: bool = Field(
        description="True if any finding is critical (forces a HITL gate)."
    )
    summary: str = Field(description="Human-readable posture summary.")
    findings: list[SecurityFinding] = Field(
        default_factory=list, description="All findings carried from the scan."
    )


@lru_cache(maxsize=None)
def scan_model_for(catalog: CatalogId) -> type[SecurityScan]:
    """Return the LLM-facing :class:`SecurityScan` model for ``catalog``.

    Built at runtime with ``create_model`` so each finding's ``category_id`` is
    a ``Literal`` of that catalog's ids (and the JSON schema shown to the model
    enumerates them). Findings derive from :class:`ScanFinding`, so the schema
    carries no ``catalog`` field. Cached per catalog.
    """
    ids: Any = Literal[tuple(CATALOGS[catalog].categories)]
    finding_model = create_model(
        "SecurityFinding",
        __base__=ScanFinding,
        category_id=(
            ids,
            Field(
                validation_alias=_CATEGORY_ALIASES, description=_CATEGORY_DESCRIPTION
            ),
        ),
    )
    return create_model(
        "SecurityScan",
        __base__=SecurityScan,
        findings=(
            list[finding_model],  # type: ignore[valid-type]
            Field(
                default_factory=list,
                description="Every finding; an empty list means no issues were found.",
            ),
        ),
    )
