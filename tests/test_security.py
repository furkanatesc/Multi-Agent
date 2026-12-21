"""Unit tests for the Security agent foundation (Sprint 5, PR#7).

This file currently covers the *deterministic* foundation — the OWASP catalog,
the score computation, and the output schemas. Agent-level tests (LLM-backed
``scan_code``/``run`` with a mock client, and the vulnerable-code samples) are
added alongside the agent implementation.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any, Optional, cast, get_args
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from src.agents.base import AgentOutputError
from src.agents.security.agent import SecurityAgent
from src.agents.security.catalogs import CATALOGS, render_catalog_block
from src.agents.security.owasp_rules import (
    OWASP_MOBILE_TOP_10,
    OWASPCategory,
    Severity,
    category_title,
    compute_score,
    has_critical,
    severity_penalty,
)
from src.agents.security.schemas import (
    SecurityFinding,
    SecurityReport,
    SecurityScan,
    scan_model_for,
)
from src.agents.security.tools import check_dependencies_tool
from src.integrations.docker_runner import CommandResult, DockerError, DockerRunner
from src.profiles import list_profiles
from src.profiles.types import CatalogId

# --------------------------------------------------------------------------- #
# OWASP catalog
# --------------------------------------------------------------------------- #


def test_catalog_covers_m1_through_m10() -> None:
    assert set(OWASP_MOBILE_TOP_10) == set(get_args(OWASPCategory))
    assert len(OWASP_MOBILE_TOP_10) == 10


def test_category_title_known_and_unknown() -> None:
    assert category_title("M9") == "Insecure Data Storage"
    assert category_title("M99") == "Unknown"


# --------------------------------------------------------------------------- #
# scoring
# --------------------------------------------------------------------------- #


def test_clean_scan_scores_100() -> None:
    assert compute_score([]) == 100


def test_penalties_subtract_from_100() -> None:
    # one high (25) + one medium (10) -> 65
    assert compute_score(["high", "medium"]) == 65


def test_single_high_finding_fails_the_gate() -> None:
    # A lone HIGH must land below PASSING_SCORE (80) so the gate routes to fix.
    from src.agents.security.owasp_rules import PASSING_SCORE

    assert compute_score(["high"]) < PASSING_SCORE


def test_score_clamped_at_zero() -> None:
    # three criticals (120) would be negative -> clamped
    assert compute_score(["critical", "critical", "critical"]) == 0


def test_info_findings_do_not_lower_score() -> None:
    assert compute_score(["info", "info"]) == 100
    assert severity_penalty("info") == 0


def test_unknown_severity_has_zero_penalty() -> None:
    assert severity_penalty("bogus") == 0


def test_severity_penalties_are_ordered() -> None:
    order = ["critical", "high", "medium", "low", "info"]
    penalties = [severity_penalty(s) for s in order]
    assert penalties == sorted(penalties, reverse=True)


# --------------------------------------------------------------------------- #
# critical detection (HITL gate trigger)
# --------------------------------------------------------------------------- #


def test_has_critical_true_only_for_critical() -> None:
    assert has_critical(["critical"]) is True
    assert has_critical(["high", "medium", "low"]) is False
    assert has_critical([]) is False


# --------------------------------------------------------------------------- #
# schemas
# --------------------------------------------------------------------------- #


def test_finding_validates_and_defaults() -> None:
    f = SecurityFinding(
        category_id="M9",
        title="Plaintext token in storage",
        severity="high",
        file="src/auth/store.ts",
        description="JWT written to AsyncStorage unencrypted.",
    )
    assert f.line is None
    assert f.recommendation is None


def test_finding_rejects_bad_category() -> None:
    # Built from a dict (not kwargs) so this is a *runtime* validation test, not
    # a static type error on the deliberately-invalid category.
    with pytest.raises(ValidationError):
        SecurityFinding.model_validate(
            {
                "category_id": "M42",  # not a valid category
                "title": "x",
                "severity": "low",
                "file": "a.ts",
                "description": "d",
            }
        )


def test_scan_defaults_to_empty_findings() -> None:
    scan = SecurityScan(summary="looks clean")
    assert scan.findings == []


def test_scan_ignores_extra_fields() -> None:
    scan = SecurityScan.model_validate(
        {"summary": "ok", "findings": [], "extra_noise": 123}
    )
    assert scan.summary == "ok"


def test_report_score_bounds_enforced() -> None:
    with pytest.raises(ValidationError):
        SecurityReport(score=101, has_critical=False, summary="x")
    with pytest.raises(ValidationError):
        SecurityReport(score=-1, has_critical=False, summary="x")


def test_severity_literal_matches_penalty_table_keys() -> None:
    # Guards against drift between the schema's Severity and the scorer.
    assert set(get_args(Severity)) == {
        "critical",
        "high",
        "medium",
        "low",
        "info",
    }


# --------------------------------------------------------------------------- #
# dependency audit tool (Docker-free, OWASP M2)
# --------------------------------------------------------------------------- #


def test_dependency_audit_flags_unpinned_npm() -> None:
    files = {
        "package.json": json.dumps(
            {"dependencies": {"left-pad": "*", "react": "18.2.0", "axios": "^1.0.0"}}
        )
    }
    result = check_dependencies_tool(files)
    assert result.available is True
    assert "left-pad" in result.output  # '*' is risky
    assert "axios" in result.output  # '^' is risky
    assert "react" not in result.output  # pinned


def test_dependency_audit_clean_when_pinned() -> None:
    files = {"package.json": json.dumps({"dependencies": {"react": "18.2.0"}})}
    result = check_dependencies_tool(files)
    assert "pinned" in result.output.lower()


def test_dependency_audit_no_manifest() -> None:
    result = check_dependencies_tool({"src/App.tsx": "code"})
    assert "no dependency manifest" in result.output.lower()


def test_dependency_audit_flags_floating_pubspec() -> None:
    files = {
        "pubspec.yaml": "dependencies:\n  http: any\n  flutter:\n    sdk: flutter\n"
    }
    result = check_dependencies_tool(files)
    assert "floating" in result.output.lower()


# --------------------------------------------------------------------------- #
# SecurityAgent (mock LLM + fake Docker runner)
# --------------------------------------------------------------------------- #


class _FakeRunner:
    """A DockerRunner stand-in returning canned scanner output (no real Docker)."""

    def __init__(self, output: str = "no findings") -> None:
        self._output = output

    def ensure_image(self, tag: str, dockerfile: str) -> None: ...

    def run_command(
        self,
        files: dict[str, str],
        image: str,
        command: str,
        install_cmd: Optional[str] = None,
    ) -> CommandResult:
        return CommandResult(0, self._output)


def _fake_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def _agent_with_scan(
    scan: dict[str, Any], costs: tuple[float, float] = (0.0, 0.07)
) -> SecurityAgent:
    """Construct a SecurityAgent wired to a mock client + fake Docker runner."""
    client = MagicMock()
    client.completion.return_value = _fake_response(json.dumps(scan))
    client.get_metrics.side_effect = [
        {"total_cost_usd": costs[0]},
        {"total_cost_usd": costs[1]},
    ]
    return SecurityAgent(
        client=client,
        system_prompt="SYSTEM",
        docker_runner=cast("DockerRunner", _FakeRunner()),
    )


def test_scan_code_clean_scores_100() -> None:
    agent = _agent_with_scan({"summary": "clean", "findings": []})
    report, cost = agent.scan_code({"src/App.tsx": "const x = 1;"})

    assert isinstance(report, SecurityReport)
    assert report.score == 100
    assert report.has_critical is False
    assert cost == pytest.approx(0.07)


def test_scan_code_single_high_scores_75_no_hitl() -> None:
    scan = {
        "summary": "one high issue",
        "findings": [
            {
                "category_id": "M5",
                "title": "Cleartext HTTP",
                "severity": "high",
                "file": "src/api.ts",
                "description": "Uses http:// for API calls.",
            }
        ],
    }
    report, _ = _agent_with_scan(scan).scan_code({"src/api.ts": "fetch('http://x')"})
    assert report.score == 75
    assert report.has_critical is False  # high does not trigger HITL


def test_scan_code_critical_sets_hitl_flag() -> None:
    scan = {
        "summary": "hardcoded secret",
        "findings": [
            {
                "category_id": "M1",
                "title": "Hardcoded API key",
                "severity": "critical",
                "file": "src/config.ts",
                "description": "Production API key committed in source.",
            }
        ],
    }
    report, _ = _agent_with_scan(scan).scan_code({"src/config.ts": "KEY='abc'"})
    assert report.score == 60
    assert report.has_critical is True


def test_run_writes_gate_state_channels() -> None:
    scan = {"summary": "clean", "findings": []}
    agent = _agent_with_scan(scan)
    update = agent.run({"source_code": {"src/App.tsx": "x"}})

    assert update["security_score"] == 100
    assert update["security_critical"] is False
    assert update["status"] == "security_scan"
    assert update["iteration_count"] == 1
    assert update["total_cost_usd"] == pytest.approx(0.07)
    assert update["messages"][0].name == "security"


def test_scanners_skipped_when_docker_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Force DockerRunner() construction to fail → LLM-only review still works.
    monkeypatch.setattr(
        "src.agents.security.agent.DockerRunner",
        MagicMock(side_effect=DockerError("daemon down")),
    )
    client = MagicMock()
    client.completion.return_value = _fake_response(
        json.dumps({"summary": "clean", "findings": []})
    )
    client.get_metrics.side_effect = [
        {"total_cost_usd": 0.0},
        {"total_cost_usd": 0.02},
    ]
    # No injected runner → agent must lazily try DockerRunner and degrade.
    agent = SecurityAgent(client=client, system_prompt="SYSTEM")

    report, _ = agent.scan_code({"src/App.tsx": "x"})
    assert report.score == 100  # degraded but functional
    assert agent.detect_secrets({"src/App.tsx": "x"}).available is False


# --------------------------------------------------------------------------- #
# per-profile catalogs (Sprint 9)
# --------------------------------------------------------------------------- #


def _finding(category_id: str, severity: str = "high") -> dict[str, Any]:
    return {
        "category_id": category_id,
        "title": "t",
        "severity": severity,
        "file": "a.py",
        "description": "d",
    }


def test_catalog_registry_matches_catalog_id_literal() -> None:
    assert set(CATALOGS) == set(get_args(CatalogId))
    for profile in list_profiles():
        assert profile.security_catalog in CATALOGS


def test_mobile_catalog_reuses_owasp_mobile_top_10() -> None:
    assert CATALOGS["owasp-mobile-2024"].categories is OWASP_MOBILE_TOP_10


def test_owasp_top10_2021_has_a01_through_a10() -> None:
    cats = CATALOGS["owasp-top10-2021"].categories
    assert list(cats) == [f"A{i:02d}" for i in range(1, 11)]
    assert cats["A01"] == "Broken Access Control"
    assert cats["A03"] == "Injection"


def test_cwe_catalog_has_at_least_eight_cwe_ids() -> None:
    cats = CATALOGS["cwe-top25"].categories
    assert len(cats) >= 8
    assert all(re.fullmatch(r"CWE-\d+", cid) for cid in cats)
    assert "CWE-78" in cats


def test_scan_model_rejects_foreign_category() -> None:
    mobile = scan_model_for("owasp-mobile-2024")
    for bad in ("A01", "M42"):
        with pytest.raises(ValidationError):
            mobile.model_validate({"summary": "s", "findings": [_finding(bad)]})
    cli = scan_model_for("cwe-top25")
    scan = cli.model_validate({"summary": "s", "findings": [_finding("CWE-78")]})
    assert scan.findings[0].category_id == "CWE-78"
    assert scan_model_for("cwe-top25") is cli  # cached per catalog


def test_scan_model_accepts_legacy_owasp_id_key() -> None:
    # The mobile prompt is byte-identical to the pre-S9 one and still names the
    # field ``owasp_id``; the legacy key must keep validating into category_id.
    raw = _finding("M9")
    raw["owasp_id"] = raw.pop("category_id")
    scan = scan_model_for("owasp-mobile-2024").model_validate(
        {"summary": "s", "findings": [raw]}
    )
    assert scan.findings[0].category_id == "M9"


def test_report_sets_catalog_and_same_score() -> None:
    scan = {
        "summary": "two issues",
        "findings": [_finding("M5", "high"), _finding("M1", "critical")],
    }
    agent = _agent_with_scan(scan)
    update = agent.run({"source_code": {"a.ts": "x"}})
    assert update["security_score"] == 35  # 100 - 25 - 40, unchanged weights
    assert update["security_critical"] is True

    report, _ = _agent_with_scan(scan).scan_code({"a.ts": "x"})
    assert report.score == 35
    assert [f.catalog for f in report.findings] == ["owasp-mobile-2024"] * 2
    assert [f.category_id for f in report.findings] == ["M5", "M1"]
    dumped = report.model_dump()
    assert dumped["findings"][0]["category_id"] == "M5"
    assert dumped["findings"][0]["catalog"] == "owasp-mobile-2024"


def test_run_uses_state_profile_catalog() -> None:
    scan = {"summary": "cmd injection", "findings": [_finding("CWE-78", "high")]}
    agent = _agent_with_scan(scan)
    update = agent.run({"source_code": {"src/app/cli.py": "x"}, "profile": "cli"})
    assert update["security_score"] == 75
    assert agent.catalog.id == "cwe-top25"


def test_run_rejects_mobile_category_for_cli_profile() -> None:
    agent = _agent_with_scan({"summary": "s", "findings": [_finding("M1")]})
    with pytest.raises(AgentOutputError):
        agent.run({"source_code": {"a.py": "x"}, "profile": "cli"})


def test_render_catalog_block_lists_every_category() -> None:
    for catalog in CATALOGS.values():
        block = render_catalog_block(catalog)
        for cid, title in catalog.categories.items():
            assert f"**{cid}** {title}" in block


def test_requirements_audit() -> None:
    files = {
        "requirements.txt": (
            'requests==2.31.0\n# c\n\n-r base.txt\npkg>=1; python_version<"3.13"\n'
        ),
        # Not at the project root → not audited.
        "sub/requirements.txt": "nested\n",
    }
    result = check_dependencies_tool(files)
    notes = [ln for ln in result.output.splitlines() if ln.startswith("- ")]
    assert len(notes) == 1
    assert "'pkg>=1'" in notes[0]
    assert "requests" not in result.output


def test_requirements_dev_file_is_audited_and_clean_when_pinned() -> None:
    assert (
        "loose" in check_dependencies_tool({"requirements-dev.txt": "loose\n"}).output
    )
    clean = check_dependencies_tool({"requirements.txt": "a==1  # pinned\n"})
    assert "pinned" in clean.output.lower()


def test_pyproject_audit() -> None:
    pyproject = (
        "[project]\n"
        'name = "app"\n'
        'dependencies = ["typer==0.12.3", "rich>=13"]\n'
        "[project.optional-dependencies]\n"
        'dev = ["pytest==8.2.0", "ruff"]\n'
    )
    result = check_dependencies_tool({"pyproject.toml": pyproject})
    notes = [ln for ln in result.output.splitlines() if ln.startswith("- ")]
    assert len(notes) == 2
    assert any("rich>=13" in n for n in notes)
    assert any("ruff" in n and "dev" in n for n in notes)

    broken = check_dependencies_tool({"pyproject.toml": "[project\nbad"})
    broken_notes = [ln for ln in broken.output.splitlines() if ln.startswith("- ")]
    assert len(broken_notes) == 1
    assert "toml" in broken_notes[0].lower()


@pytest.mark.parametrize(
    ("profile", "category", "expected_catalog"),
    [("mobile", "M1", "owasp-mobile-2024"), ("cli", "CWE-78", "cwe-top25")],
)
@pytest.mark.parametrize("junk", ["cwe-top25", "OWASP Mobile Top 10 (2024)"])
def test_scan_ignores_llm_supplied_catalog(
    profile: str, category: str, expected_catalog: str, junk: str
) -> None:
    # ``catalog`` is agent-stamped, not LLM-facing: a stray (wrong id or display
    # name) value from the model must be dropped, never crash the run.
    raw = {**_finding(category), "catalog": junk}
    agent = _agent_with_scan({"summary": "s", "findings": [raw]})
    agent.use_profile(profile)
    report, _ = agent.scan_code({"a.py": "x"})
    assert [f.catalog for f in report.findings] == [expected_catalog]
    assert [f.category_id for f in report.findings] == [category]


def test_catalog_absent_from_llm_scan_schema() -> None:
    for catalog_id in CATALOGS:
        schema = scan_model_for(cast(CatalogId, catalog_id)).model_json_schema()
        finding_props = schema["$defs"]["SecurityFinding"]["properties"]
        assert "catalog" not in finding_props
        assert "category_id" in finding_props


def test_pyproject_without_project_table_is_flagged_not_audited() -> None:
    result = check_dependencies_tool({"pyproject.toml": "[tool.ruff]\nline = 88\n"})
    notes = [ln for ln in result.output.splitlines() if ln.startswith("- ")]
    assert len(notes) == 1
    assert "no [project] table" in notes[0]
    assert "not audited" in notes[0]


def test_python_wildcard_equals_pin_is_not_pinned() -> None:
    req = check_dependencies_tool({"requirements.txt": "pkg==1.*\nok==1.2.3\n"})
    assert "pkg==1.*" in req.output
    assert "ok==1.2.3" not in req.output
    toml = check_dependencies_tool(
        {"pyproject.toml": '[project]\nname="x"\ndependencies=["w==2.*","e==2.0"]\n'}
    )
    assert "w==2.*" in toml.output
    assert "e==2.0" not in toml.output
