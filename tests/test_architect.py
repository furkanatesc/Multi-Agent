"""Unit tests for the Architect agent (mock LLM) and its helper tools."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.agents.architect.agent import ArchitectAgent
from src.agents.architect.schemas import ADRDocument, TechStack
from src.agents.architect.tools import analyze_requirements, default_folder_structure
from src.agents.base import AgentOutputError
from src.profiles import get_profile

_MOBILE = get_profile("mobile")

# A complete, valid ADRDocument as the LLM would return it.
_VALID_ADR: dict[str, Any] = {
    "project_name": "ShopEasy",
    "summary": "Cross-platform e-commerce app with offline cart.",
    "architecture_pattern": "clean-architecture",
    "tech_stack": {
        "platform": "react-native",
        "language": "TypeScript",
        "framework": "React Native",
        "state_management": "Redux Toolkit",
        "key_libraries": ["react-navigation", "axios"],
    },
    "folder_structure": {
        "description": "Feature-first",
        "entries": [{"path": "src/features/cart/", "purpose": "Cart feature"}],
    },
    "decisions": [
        {
            "id": "ADR-001",
            "title": "Use React Native",
            "context": "Need fast cross-platform delivery for an e-commerce MVP.",
            "decision": "Adopt React Native with Redux Toolkit.",
            "consequences": "Shared codebase; JS ecosystem.",
            "alternatives_considered": ["Flutter", "Native"],
        }
    ],
}

_VALID_ADR_FLUTTER: dict[str, Any] = {
    **_VALID_ADR,
    "tech_stack": {**_VALID_ADR["tech_stack"], "platform": "flutter"},
}


def _fake_response(content: str) -> SimpleNamespace:
    """Build an OpenAI/LiteLLM-shaped response with the given message content."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def _agent_with_response(
    content: str, costs: tuple[float, float] = (0.0, 0.05)
) -> ArchitectAgent:
    """Construct an ArchitectAgent wired to a mock client returning ``content``."""
    client = MagicMock()
    client.completion.return_value = _fake_response(content)
    # current_cost() is read before and after each completion.
    client.get_metrics.side_effect = [
        {"total_cost_usd": costs[0]},
        {"total_cost_usd": costs[1]},
    ]
    return ArchitectAgent(client=client, system_prompt="SYSTEM")


# --------------------------------------------------------------------------- #
# generate_adr / run
# --------------------------------------------------------------------------- #


def test_generate_adr_returns_valid_document() -> None:
    agent = _agent_with_response(json.dumps(_VALID_ADR))
    doc, cost = agent.generate_adr("Build an e-commerce app")

    assert isinstance(doc, ADRDocument)
    assert doc.project_name == "ShopEasy"
    assert doc.tech_stack.platform == "react-native"
    assert doc.architecture_pattern == "clean-architecture"
    assert cost == pytest.approx(0.05)


def test_run_writes_partial_state() -> None:
    agent = _agent_with_response(json.dumps(_VALID_ADR))
    update = agent.run({"prompt": "Build an e-commerce app", "platform": None})

    assert update["platform"] == "react-native"
    assert update["architecture_spec"]["project_name"] == "ShopEasy"
    assert update["total_cost_usd"] == pytest.approx(0.05)
    assert update["iteration_count"] == 1
    assert update["status"] == "coding"
    assert update["next_agent"] == "coder"


def test_folder_structure_backfilled_when_missing() -> None:
    adr = {**_VALID_ADR, "folder_structure": {"description": "", "entries": []}}
    agent = _agent_with_response(json.dumps(adr))
    doc, _ = agent.generate_adr("Build a Flutter game")

    # Empty entries -> default layout injected based on the tech stack.
    assert len(doc.folder_structure.entries) > 0


def test_non_json_output_raises() -> None:
    agent = _agent_with_response("not json at all")
    with pytest.raises(AgentOutputError):
        agent.generate_adr("Build something")


def test_schema_validation_error_raises() -> None:
    # Missing required fields (e.g. tech_stack) -> validation failure.
    agent = _agent_with_response(json.dumps({"project_name": "X"}))
    with pytest.raises(AgentOutputError):
        agent.generate_adr("Build something")


# --------------------------------------------------------------------------- #
# helper tools
# --------------------------------------------------------------------------- #


def test_analyze_requirements_suggests_react_native_for_ecommerce() -> None:
    result = analyze_requirements(
        "Build an e-commerce marketplace with a social feed", _MOBILE
    )
    assert result["suggested_platform"] == "react-native"


def test_analyze_requirements_suggests_flutter_for_performance() -> None:
    result = analyze_requirements(
        "A high performance real-time gaming app with heavy graphics", _MOBILE
    )
    assert result["suggested_platform"] == "flutter"


def test_analyze_requirements_neutral_when_no_signals() -> None:
    result = analyze_requirements("A simple utility", _MOBILE)
    assert result["suggested_platform"] is None


def test_default_folder_structure_per_framework() -> None:
    rn = default_folder_structure(
        TechStack(
            platform="react-native",
            language="TS",
            framework="React Native",
            state_management="Redux",
        ),
        _MOBILE,
    )
    flutter = default_folder_structure(
        TechStack(
            platform="flutter",
            language="Dart",
            framework="Flutter",
            state_management="Riverpod",
        ),
        _MOBILE,
    )
    assert any(e.path.startswith("src/") for e in rn.entries)
    assert any(e.path.startswith("lib/") for e in flutter.entries)


def test_analyze_requirements_mobile_parity() -> None:
    assert analyze_requirements(
        "Build an e-commerce marketplace with a social feed", _MOBILE
    ) == {
        "suggested_platform": "react-native",
        "flutter_signals": ["ar"],
        "react_native_signals": ["e-commerce", "social", "feed", "marketplace"],
    }
    assert analyze_requirements(
        "A high performance real-time gaming app with heavy graphics", _MOBILE
    ) == {
        "suggested_platform": "flutter",
        "flutter_signals": ["gaming", "real-time", "high performance", "graphics"],
        "react_native_signals": [],
    }


def test_analyze_requirements_profile_without_signals() -> None:
    result = analyze_requirements("Build an e-commerce shop", get_profile("web"))
    assert result == {"suggested_platform": None}


def test_default_folder_structure_precedence() -> None:
    # Flutter is checked before React Native, exactly as before profiles.
    layout = default_folder_structure(
        TechStack(
            platform="flutter",
            language="TS",
            framework="React Native",
            state_management="Redux",
        ),
        _MOBILE,
    )
    assert layout.description == "Feature-first Flutter layout (Clean Architecture)."
    assert layout.entries[0].path == "lib/features/"


def test_default_folder_structure_generic_fallback() -> None:
    layout = default_folder_structure(
        TechStack(
            platform="native-ios",
            language="Swift",
            framework="SwiftUI",
            state_management="Combine",
        ),
        _MOBILE,
    )
    assert layout.description == "Generic feature-first layout."


def test_default_folder_structure_web_profile() -> None:
    layout = default_folder_structure(
        TechStack(
            platform="react-vite",
            language="TS",
            framework="React",
            state_management="Zustand",
        ),
        get_profile("web"),
    )
    assert layout.description == "Feature-first React + Vite layout."


def test_architect_coerces_foreign_platform() -> None:
    agent = _agent_with_response(json.dumps(_VALID_ADR_FLUTTER))
    update = agent.run({"prompt": "Build a todo web app", "profile": "web"})

    assert update["platform"] == "react-vite"
    assert update["architecture_spec"]["tech_stack"]["platform"] == "react-vite"


def test_architect_single_platform_profile_hints_default() -> None:
    agent = _agent_with_response(json.dumps(_VALID_ADR))
    hint = agent._hint_line(None, "A simple utility", get_profile("cli"))
    assert "python-typer" in hint


def test_architect_explicit_system_prompt_wins_for_every_profile() -> None:
    agent = _agent_with_response(json.dumps(_VALID_ADR))
    agent.run({"prompt": "Build a todo web app", "profile": "web"})
    assert isinstance(agent.client, MagicMock)
    assert _system_content(agent.client) == "SYSTEM"


def test_architect_renders_profile_prompt_without_override() -> None:
    client = MagicMock()
    client.completion.return_value = _fake_response(json.dumps(_VALID_ADR_FLUTTER))
    client.get_metrics.side_effect = [{"total_cost_usd": 0.0}, {"total_cost_usd": 0.0}]
    agent = ArchitectAgent(client=client)
    agent.run({"prompt": "Build a todo CLI", "profile": "cli"})

    system = _system_content(client)
    assert "`python-typer`" in system
    assert "mobile" not in system.lower()


def _system_content(client: MagicMock) -> str:
    return str(client.completion.call_args.kwargs["messages"][0]["content"])


def _adr_with_platform(
    platform: str, entries: bool = True, framework: str = "React Native"
) -> str:
    stack = {**_VALID_ADR["tech_stack"], "platform": platform, "framework": framework}
    adr = {**_VALID_ADR, "tech_stack": stack}
    if not entries:
        adr["folder_structure"] = {"description": "none", "entries": []}
    return json.dumps(adr)


@pytest.mark.parametrize(
    ("profile", "llm_platform", "expected"),
    [
        ("web", "react", "react-vite"),
        ("web", "vite", "react-vite"),
        ("cli", "typer", "python-typer"),
        ("mobile", "garbage-os", "react-native"),
    ],
)
def test_architect_coerces_unknown_platform_without_crashing(
    monkeypatch: pytest.MonkeyPatch, profile: str, llm_platform: str, expected: str
) -> None:
    # Spec §5.3: a platform outside the global Platform literal is coerced to
    # the profile default (logged), never an AgentOutputError.
    log = MagicMock()
    monkeypatch.setattr("src.agents.architect.agent.logger", log)
    agent = _agent_with_response(_adr_with_platform(llm_platform))
    update = agent.run({"prompt": "Build a thing", "profile": profile})

    assert update["platform"] == expected
    assert update["architecture_spec"]["tech_stack"]["platform"] == expected
    log.warning.assert_called_once()
    assert log.warning.call_args.kwargs["chosen"] == llm_platform


def test_architect_backfills_layout_after_platform_coercion() -> None:
    # A foreign platform is coerced first, so the backfilled layout is the one
    # of the coerced (profile default) platform, not a generic fallback.
    # Framework names no layout alias, so only the platform can pick the layout.
    raw = _adr_with_platform("react-vite", entries=False, framework="Vite")
    agent = _agent_with_response(raw)
    update = agent.run({"prompt": "Build an app", "profile": "mobile"})

    rn_layout = _MOBILE.spec_for("react-native").layout
    assert rn_layout is not None
    folder = update["architecture_spec"]["folder_structure"]
    assert update["platform"] == "react-native"
    assert folder["description"] == rn_layout.description


@pytest.mark.parametrize(
    ("profile", "llm_platform", "expected"),
    [("web", "react", "react-vite"), ("mobile", "garbage-os", "react-native")],
)
def test_select_tech_stack_coerces_unknown_platform(
    monkeypatch: pytest.MonkeyPatch, profile: str, llm_platform: str, expected: str
) -> None:
    log = MagicMock()
    monkeypatch.setattr("src.agents.architect.agent.logger", log)
    agent = _agent_with_response(
        json.dumps({**_VALID_ADR["tech_stack"], "platform": llm_platform})
    )
    agent.use_profile(profile)
    stack, _ = agent.select_tech_stack("Build a thing")

    assert stack.platform == expected
    log.warning.assert_called_once()
    assert log.warning.call_args.kwargs["chosen"] == llm_platform


def test_layout_for_unknown_priority_platform_raises_clear_error() -> None:
    from dataclasses import replace

    from src.agents.architect.tools import _layout_for

    web = get_profile("web")
    broken = replace(web, layout_priority=("electron",))
    stack = TechStack.model_validate(
        {**_VALID_ADR["tech_stack"], "platform": "react-vite"}
    )
    with pytest.raises(ValueError, match=r"electron.*web"):
        _layout_for(stack, broken)
