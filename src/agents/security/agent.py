"""SecurityAgent: SAST + secret/dependency review producing a scored report.

Built directly on :class:`BaseAgent` (LiteLLM + structured output) per the
project's #2 decision — like the Architect, this is a single-shot structured
agent, not a tool-loop. The flow:

    gather evidence (dependency audit + semgrep/gitleaks if Docker is up)
      → ask the LLM for a ``SecurityScan`` (summary + findings), validated
        against the run profile's catalog (``scan_model_for``)
      → compute ``SecurityReport`` (score + has_critical) deterministically
        from the findings via ``owasp_rules`` — the gate never trusts LLM math.

When Docker is unavailable the scanners are skipped and the agent still produces
an LLM-only review (degraded but functional).
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Optional

from langchain_core.messages import AIMessage

from src.agents.base import BaseAgent
from src.agents.security.catalogs import CATALOGS, Catalog, catalog_prompt_vars
from src.agents.security.owasp_rules import compute_score, has_critical
from src.agents.security.schemas import (
    SecurityFinding,
    SecurityReport,
    SecurityScan,
    scan_model_for,
)
from src.agents.security.tools import (
    ToolResult,
    check_dependencies_tool,
    run_gitleaks_tool,
    run_semgrep_tool,
)
from src.core.logging import logger
from src.integrations.docker_runner import DockerError, DockerRunner
from src.integrations.litellm_client import LiteLLMClient
from src.orchestrator.state import AgentState
from src.profiles import get_profile
from src.profiles.prompts import render_prompt
from src.profiles.types import CatalogId

# Cap how much source we inline into the prompt (defensive token budget).
_MAX_PROMPT_CHARS = 24_000


def _catalog_for(profile_id: Optional[str]) -> Catalog:
    """Return the security catalog of ``profile_id`` (None -> mobile)."""
    return CATALOGS[get_profile(profile_id).security_catalog]


@lru_cache(maxsize=None)
def _load_system_prompt(profile_id: Optional[str] = None) -> str:
    """Render the Security system prompt for ``profile_id`` (None -> mobile)."""
    profile = get_profile(profile_id)
    extra = catalog_prompt_vars(CATALOGS[profile.security_catalog])
    return render_prompt("security", profile, extra)


@lru_cache(maxsize=None)
def _scan_schema_json(catalog_id: CatalogId) -> str:
    """Compact JSON schema of the catalog's SecurityScan, for the user prompt."""
    return json.dumps(scan_model_for(catalog_id).model_json_schema())


class SecurityAgent(BaseAgent):
    """Scans generated code against the profile's catalog and scores it."""

    name = "security"
    model_route = "security-model"

    def __init__(
        self,
        client: Optional[LiteLLMClient] = None,
        system_prompt: Optional[str] = None,
        docker_runner: Optional[DockerRunner] = None,
    ) -> None:
        super().__init__(client)
        self._prompt_override = system_prompt or None
        self._system_prompt = system_prompt or _load_system_prompt()
        self._catalog = _catalog_for(None)
        # Explicitly injected runner (tests) bypasses lazy connection.
        self._docker_runner = docker_runner

    @property
    def catalog(self) -> Catalog:
        """The security catalog findings are classified against."""
        return self._catalog

    def use_profile(self, profile_id: Optional[str]) -> None:
        """Bind the catalog + system prompt of ``profile_id`` (None -> mobile).

        An explicit ``system_prompt`` passed to the constructor always wins; the
        catalog (and so the scan schema) still follows the profile.
        """
        self._catalog = _catalog_for(profile_id)
        if self._prompt_override is None:
            self._system_prompt = _load_system_prompt(profile_id)

    # --- public API (per sprint plan) ------------------------------------- #

    def scan_code(self, files: dict[str, str]) -> tuple[SecurityReport, float]:
        """Review ``files`` and return a scored :class:`SecurityReport` + cost."""
        evidence = self._gather_evidence(files)
        messages = [
            {"role": "system", "content": self._system_prompt},
            {
                "role": "user",
                "content": (
                    f"Review these source files for security issues.\n\n"
                    f"=== SCANNER EVIDENCE ===\n{evidence}\n\n"
                    f"=== SOURCE FILES ===\n{self._render_files(files)}\n\n"
                    f"Return ONLY JSON matching this SecurityScan schema:\n"
                    f"{_scan_schema_json(self._catalog.id)}"
                ),
            },
        ]
        scan, cost = self.complete_structured(
            messages, scan_model_for(self._catalog.id)
        )
        return self._build_report(scan, self._catalog), cost

    def audit_dependencies(self, files: dict[str, str]) -> ToolResult:
        """Run the Docker-free dependency manifest audit (supply chain)."""
        return check_dependencies_tool(files)

    def detect_secrets(self, files: dict[str, str]) -> ToolResult:
        """Run gitleaks secret detection; unavailable without Docker."""
        runner = self._runner()
        if runner is None:
            return ToolResult(name="gitleaks", available=False, output="")
        return run_gitleaks_tool(runner, files)

    # --- graph node entry point ------------------------------------------- #

    def run(self, state: AgentState) -> dict[str, Any]:
        """Scan the current source and return a partial state update.

        Writes ``security_score`` and ``security_critical`` so the downstream
        ``security_gate`` edge can route (proceed / fix / block_hitl).
        """
        self.use_profile(state.get("profile"))
        files = state.get("source_code") or {}
        report, cost = self.scan_code(files)

        logger.info(
            "Security scan complete",
            catalog=self._catalog.id,
            score=report.score,
            has_critical=report.has_critical,
            findings=len(report.findings),
        )
        return {
            "messages": [
                AIMessage(
                    content=(
                        f"[security] score={report.score}/100, "
                        f"{len(report.findings)} finding(s), "
                        f"critical={report.has_critical}"
                    ),
                    name=self.name,
                )
            ],
            "security_score": report.score,
            "security_critical": report.has_critical,
            "total_cost_usd": cost,
            "iteration_count": 1,
            "status": "security_scan",
        }

    # --- internals -------------------------------------------------------- #

    @staticmethod
    def _build_report(scan: SecurityScan, catalog: Catalog) -> SecurityReport:
        """Derive the gate-critical score/critical flag from the LLM findings.

        Every LLM :class:`ScanFinding` is re-validated as a
        :class:`SecurityFinding` stamped with ``catalog`` (the model never
        supplies it; scoring ignores categories entirely).
        """
        severities = [f.severity for f in scan.findings]
        findings = [
            SecurityFinding.model_validate({**f.model_dump(), "catalog": catalog.id})
            for f in scan.findings
        ]
        return SecurityReport(
            score=compute_score(severities),
            has_critical=has_critical(severities),
            summary=scan.summary,
            findings=findings,
        )

    def _runner(self) -> Optional[DockerRunner]:
        """Return a DockerRunner, or ``None`` if the daemon is unavailable."""
        if self._docker_runner is not None:
            return self._docker_runner
        try:
            self._docker_runner = DockerRunner()
        except DockerError:
            logger.warning("Docker unavailable; security scanners skipped")
            return None
        return self._docker_runner

    def _gather_evidence(self, files: dict[str, str]) -> str:
        """Collect dependency-audit + (if Docker is up) semgrep/gitleaks output."""
        blocks = [check_dependencies_tool(files).as_prompt_block()]

        runner = self._runner()
        if runner is not None:
            blocks.append(run_semgrep_tool(runner, files).as_prompt_block())
            blocks.append(run_gitleaks_tool(runner, files).as_prompt_block())
        else:
            blocks.append("### semgrep: unavailable (skipped)")
            blocks.append("### gitleaks: unavailable (skipped)")

        return "\n\n".join(blocks)

    @staticmethod
    def _render_files(files: dict[str, str]) -> str:
        """Render the file map as labelled blocks, bounded by a char budget."""
        if not files:
            return "(no source files were generated)"
        out: list[str] = []
        used = 0
        for path, content in files.items():
            block = f"--- FILE: {path} ---\n{content}"
            if used + len(block) > _MAX_PROMPT_CHARS:
                out.append("--- (remaining files omitted for length) ---")
                break
            out.append(block)
            used += len(block)
        return "\n\n".join(out)
