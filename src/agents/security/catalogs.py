"""Security category catalogs, one per target-profile family.

Each :class:`~src.profiles.types.TargetProfile` names a ``security_catalog``;
this module maps that id to the categories the Security agent classifies
findings against, and renders the catalog's section of the system prompt.

* ``owasp-mobile-2024`` — OWASP Mobile Top 10 (2024), reusing
  :data:`~src.agents.security.owasp_rules.OWASP_MOBILE_TOP_10`. Its prompt
  rendering reproduces the pre-profile prompt byte-for-byte (mobile parity).
* ``owasp-top10-2021`` — OWASP Top 10 (2021), A01-A10 (web + desktop).
* ``cwe-top25`` — a curated, CLI-relevant subset of the CWE Top 25 (cli).

Scoring is catalog-independent: ``compute_score`` / ``has_critical`` only look
at severities, so every catalog shares the same deterministic gate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional

from src.agents.security.owasp_rules import OWASP_MOBILE_TOP_10
from src.profiles.types import CatalogId


@dataclass(frozen=True)
class Catalog:
    """A security category checklist.

    Attributes:
        id: Catalog identifier (matches ``TargetProfile.security_catalog``).
        name: Human-readable catalog name used in the prompt.
        categories: Ordered ``{category_id: official title}`` map.
        hints: Optional ``{category_id: short guidance}`` appended in the prompt.
        id_hint: How the prompt summarises the allowed ids (``None`` -> list
            every id).
        prompt_id_field: Finding key the prompt tells the model to emit. The
            mobile prompt keeps the legacy ``owasp_id`` wording for byte parity;
            the schema accepts it as an alias of ``category_id``.
    """

    id: CatalogId
    name: str
    categories: Mapping[str, str]
    hints: Mapping[str, str] = field(default_factory=dict)
    id_hint: Optional[str] = None
    prompt_id_field: str = "category_id"


_OWASP_MOBILE_HINTS: dict[str, str] = {
    "M1": "hardcoded secrets, API keys, passwords.",
    "M2": "risky/unpinned/abandoned dependencies.",
    "M3": "weak/missing auth, broken access control.",
    "M4": "injection, unsanitized input, XSS.",
    "M5": "cleartext HTTP, disabled TLS verification.",
    "M6": "PII leakage, excessive data collection.",
    "M7": "missing obfuscation/anti-tamper (advisory).",
    "M8": "debug flags, permissive CORS, exported components.",
    "M9": "plaintext tokens/PII in local storage / logs.",
    "M10": "weak algorithms, hardcoded keys/IVs, bad randomness.",
}

OWASP_TOP_10_2021: dict[str, str] = {
    "A01": "Broken Access Control",
    "A02": "Cryptographic Failures",
    "A03": "Injection",
    "A04": "Insecure Design",
    "A05": "Security Misconfiguration",
    "A06": "Vulnerable and Outdated Components",
    "A07": "Identification and Authentication Failures",
    "A08": "Software and Data Integrity Failures",
    "A09": "Security Logging and Monitoring Failures",
    "A10": "Server-Side Request Forgery (SSRF)",
}
"""OWASP Top 10 (2021) ``{id: official title}``."""

_OWASP_TOP_10_HINTS: dict[str, str] = {
    "A01": "missing authorization checks, IDOR, path traversal.",
    "A02": "cleartext transport/storage, weak algorithms, hardcoded keys.",
    "A03": "SQL/command injection, XSS, unsanitized input.",
    "A04": "missing threat modelling, unsafe business-logic flows.",
    "A05": "debug mode, permissive CORS, default credentials, verbose errors.",
    "A06": "unpinned, abandoned or known-vulnerable dependencies.",
    "A07": "weak/missing authentication, broken session handling.",
    "A08": "unsafe deserialization, unsigned updates, untrusted CDNs.",
    "A09": "secrets/PII in logs, missing audit of security events.",
    "A10": "server-side fetches of user-controlled URLs.",
}

CWE_TOP_25_CLI: dict[str, str] = {
    "CWE-78": (
        "Improper Neutralization of Special Elements used in an OS Command "
        "('OS Command Injection')"
    ),
    "CWE-77": (
        "Improper Neutralization of Special Elements used in a Command "
        "('Command Injection')"
    ),
    "CWE-22": (
        "Improper Limitation of a Pathname to a Restricted Directory ('Path Traversal')"
    ),
    "CWE-94": "Improper Control of Generation of Code ('Code Injection')",
    "CWE-502": "Deserialization of Untrusted Data",
    "CWE-20": "Improper Input Validation",
    "CWE-798": "Use of Hard-coded Credentials",
    "CWE-89": (
        "Improper Neutralization of Special Elements used in an SQL Command "
        "('SQL Injection')"
    ),
    "CWE-276": "Incorrect Default Permissions",
    "CWE-400": "Uncontrolled Resource Consumption",
    "CWE-200": "Exposure of Sensitive Information to an Unauthorized Actor",
}
"""CLI-relevant subset of the CWE Top 25 ``{id: official name}``."""

_CWE_HINTS: dict[str, str] = {
    "CWE-78": "shell=True / os.system with user-controlled arguments.",
    "CWE-77": "user input spliced into command strings.",
    "CWE-22": "file paths from arguments not confined to an allowed root.",
    "CWE-94": "eval/exec of user input or config.",
    "CWE-502": "pickle/yaml.load of untrusted files.",
    "CWE-20": "unvalidated CLI arguments, env vars or file contents.",
    "CWE-798": "hardcoded tokens, passwords or API keys.",
    "CWE-89": "SQL built by string formatting.",
    "CWE-276": "world-writable files/dirs, unsafe umask.",
    "CWE-400": "unbounded reads/loops over user-supplied input.",
    "CWE-200": "secrets or PII printed to stdout/logs or error traces.",
}

CATALOGS: dict[CatalogId, Catalog] = {
    "owasp-mobile-2024": Catalog(
        id="owasp-mobile-2024",
        name="OWASP Mobile Top 10 (2024)",
        categories=OWASP_MOBILE_TOP_10,
        hints=_OWASP_MOBILE_HINTS,
        id_hint="`M1`..`M10`",
        prompt_id_field="owasp_id",
    ),
    "owasp-top10-2021": Catalog(
        id="owasp-top10-2021",
        name="OWASP Top 10 (2021)",
        categories=OWASP_TOP_10_2021,
        hints=_OWASP_TOP_10_HINTS,
        id_hint="`A01`..`A10`",
    ),
    "cwe-top25": Catalog(
        id="cwe-top25",
        name="CWE Top 25 (CLI-relevant subset)",
        categories=CWE_TOP_25_CLI,
        hints=_CWE_HINTS,
    ),
}
"""Every security catalog, keyed by :data:`CatalogId`."""


def render_catalog_block(catalog: Catalog) -> str:
    """Render the catalog as the prompt's bullet list (no trailing newline).

    One ``- **<id>** <title>[ — <hint>]`` line per category, in catalog order.
    """
    lines: list[str] = []
    for cid, title in catalog.categories.items():
        hint = catalog.hints.get(cid)
        suffix = f" — {hint}" if hint else ""
        lines.append(f"- **{cid}** {title}{suffix}")
    return "\n".join(lines)


def catalog_prompt_vars(catalog: Catalog) -> dict[str, str]:
    """Return the ``extra`` placeholder values for the security prompt."""
    ids = catalog.id_hint or ", ".join(f"`{cid}`" for cid in catalog.categories)
    return {
        "security_catalog_name": catalog.name,
        "security_catalog_block": render_catalog_block(catalog),
        "security_category_field": f"`{catalog.prompt_id_field}` (one of {ids})",
    }
