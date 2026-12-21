"""Tests for profile-templated agent system prompts (``src.profiles.prompts``)."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.agents.architect.agent import ArchitectAgent
from src.agents.coder.agent import CoderAgent
from src.agents.coder.inner_loop import InnerLoopRunner
from src.agents.reviewer.agent import ReviewerAgent
from src.agents.security.agent import SecurityAgent
from src.agents.security.catalogs import CATALOGS, catalog_prompt_vars
from src.agents.test_generator import agent as test_generator_agent
from src.integrations.docker_runner import CommandResult, RunResult
from src.profiles import get_profile, list_profiles
from src.profiles.prompts import render_prompt

_PROMPTS = ("architect", "coder", "reviewer", "test_generator")
_FIXTURES = Path(__file__).parent / "fixtures" / "prompts" / "mobile"


@pytest.mark.parametrize("name", _PROMPTS)
def test_mobile_prompts_render_identically(name: str) -> None:
    expected = (_FIXTURES / f"{name}_system.md").read_text(encoding="utf-8")
    assert render_prompt(name, get_profile("mobile")) == expected


@pytest.mark.parametrize("name", _PROMPTS)
@pytest.mark.parametrize("profile_id", [p.id for p in list_profiles()])
def test_every_prompt_renders_for_every_profile(name: str, profile_id: str) -> None:
    rendered = render_prompt(name, get_profile(profile_id))
    assert "{{" not in rendered
    assert "}}" not in rendered


@pytest.mark.parametrize("name", _PROMPTS)
@pytest.mark.parametrize("profile_id", ["web", "desktop", "cli"])
def test_non_mobile_prompts_do_not_say_mobile(name: str, profile_id: str) -> None:
    rendered = render_prompt(name, get_profile(profile_id))
    assert "mobile" not in rendered.lower()


def _security_prompt(profile_id: str) -> str:
    profile = get_profile(profile_id)
    extra = catalog_prompt_vars(CATALOGS[profile.security_catalog])
    return render_prompt("security", profile, extra)


def test_mobile_security_prompt_renders_identically() -> None:
    expected = (_FIXTURES / "security_system.md").read_text(encoding="utf-8")
    assert _security_prompt("mobile") == expected


@pytest.mark.parametrize("profile_id", ["web", "desktop", "cli"])
def test_non_mobile_security_prompt_uses_profile_catalog(profile_id: str) -> None:
    rendered = _security_prompt(profile_id)
    catalog = CATALOGS[get_profile(profile_id).security_catalog]
    assert "{{" not in rendered
    assert "mobile" not in rendered.lower()
    assert f"## {catalog.name} categories" in rendered
    assert "`category_id`" in rendered
    for cid in catalog.categories:
        assert f"**{cid}**" in rendered


def test_security_agent_defaults_to_mobile_prompt() -> None:
    agent = SecurityAgent(client=MagicMock(), docker_runner=MagicMock())
    assert agent._system_prompt == _security_prompt("mobile")
    assert agent.catalog.id == "owasp-mobile-2024"


@pytest.mark.parametrize("profile_id", ["web", "desktop", "cli"])
def test_security_agent_use_profile(profile_id: str) -> None:
    agent = SecurityAgent(client=MagicMock(), docker_runner=MagicMock())
    agent.use_profile(profile_id)
    assert agent._system_prompt == _security_prompt(profile_id)
    assert agent.catalog.id == get_profile(profile_id).security_catalog


def test_security_agent_explicit_system_prompt_wins() -> None:
    agent = SecurityAgent(
        client=MagicMock(), system_prompt="SYSTEM", docker_runner=MagicMock()
    )
    agent.use_profile("cli")
    assert agent._system_prompt == "SYSTEM"
    # The catalog (schema) still follows the profile even with an override.
    assert agent.catalog.id == "cwe-top25"


@pytest.mark.parametrize("name", ["coder", "test_generator"])
def test_desktop_prompts_keep_logic_out_of_electron(name: str) -> None:
    rendered = render_prompt(name, get_profile("desktop"))
    assert "Xvfb" in rendered
    assert "electron" in rendered.lower()


def test_render_prompt_extra_overrides_and_missing_key_raises() -> None:
    profile = get_profile("web")
    rendered = render_prompt("reviewer", profile, {"app_kind": "widgets for cats"})
    assert "widgets for cats" in rendered
    bare = replace(profile, prompt_vars={})
    # A non-None ``extra`` bypasses the (name, profile.id) cache.
    with pytest.raises(KeyError, match="app_kind"):
        render_prompt("reviewer", bare, {})


def test_render_prompt_is_cached_per_profile() -> None:
    profile = get_profile("cli")
    assert render_prompt("coder", profile) is render_prompt("coder", profile)


# --------------------------------------------------------------------------- #
# agents render the run's profile prompt; an explicit system_prompt wins
# --------------------------------------------------------------------------- #

_AGENTS: list[tuple[str, type[Any]]] = [
    ("architect", ArchitectAgent),
    ("coder", CoderAgent),
    ("reviewer", ReviewerAgent),
    ("test_generator", test_generator_agent.TestGeneratorAgent),
]


@pytest.mark.parametrize(("name", "cls"), _AGENTS)
def test_agent_defaults_to_mobile_prompt(name: str, cls: type[Any]) -> None:
    agent = cls(client=MagicMock())
    assert agent._system_prompt == render_prompt(name, get_profile("mobile"))


@pytest.mark.parametrize(("name", "cls"), _AGENTS)
def test_agent_use_profile_renders_profile_prompt(name: str, cls: type[Any]) -> None:
    agent = cls(client=MagicMock())
    agent.use_profile("cli")
    assert agent._system_prompt == render_prompt(name, get_profile("cli"))


@pytest.mark.parametrize(("name", "cls"), _AGENTS)
@pytest.mark.parametrize("profile_id", [p.id for p in list_profiles()])
def test_agent_explicit_system_prompt_wins(
    name: str, cls: type[Any], profile_id: str
) -> None:
    agent = cls(client=MagicMock(), system_prompt="SYSTEM")
    agent.use_profile(profile_id)
    assert agent._system_prompt == "SYSTEM"


@pytest.mark.parametrize(
    ("cls", "state"),
    [
        (CoderAgent, {"prompt": "x", "profile": "web"}),
        (ReviewerAgent, {"source_code": {}, "profile": "web"}),
        (
            test_generator_agent.TestGeneratorAgent,
            {"source_code": {}, "profile": "web"},
        ),
        (SecurityAgent, {"source_code": {}, "profile": "web"}),
    ],
)
def test_agent_run_binds_state_profile(cls: type[Any], state: dict[str, Any]) -> None:
    agent = cls(client=MagicMock())
    with patch.object(cls, "use_profile", side_effect=RuntimeError("bound")) as bind:
        with pytest.raises(RuntimeError, match="bound"):
            agent.run(state)
    bind.assert_called_once_with("web")


def test_inner_loop_binds_coder_to_profile() -> None:
    coder = MagicMock()
    docker = MagicMock()
    docker.run_checks.return_value = RunResult(
        lint=CommandResult(0, "lint"), tests=CommandResult(0, "tests")
    )
    InnerLoopRunner(coder=coder, docker_runner=docker).run({}, "electron", "desktop")
    coder.use_profile.assert_called_once_with("desktop")


@pytest.mark.parametrize("profile_id", ["web", "desktop", "cli"])
def test_non_mobile_test_generator_prompt_has_no_widget(profile_id: str) -> None:
    rendered = render_prompt("test_generator", get_profile(profile_id))
    assert "widget" not in rendered.lower()


def test_prompt_vars_are_immutable() -> None:
    for profile in list_profiles():
        with pytest.raises(TypeError):
            profile.prompt_vars["app_kind"] = "x"  # type: ignore[index]


def test_render_prompt_cache_key_tracks_prompt_vars() -> None:
    web = get_profile("web")
    tweaked = replace(web, prompt_vars={**web.prompt_vars, "app_kind": "gadgets"})
    assert "gadgets" in render_prompt("reviewer", tweaked)
    assert "gadgets" not in render_prompt("reviewer", web)
