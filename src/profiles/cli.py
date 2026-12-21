"""CLI target profile (Python + Typer)."""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from src.profiles.types import (
    DemoFixture,
    Layout,
    PlatformSpec,
    TargetProfile,
    Toolchain,
)

_PY_TOOLCHAIN = Toolchain(
    image="mobile-agent-python",
    dockerfile="docker/Dockerfile.python",
    install_cmd='pip install -q -e ".[dev]"',
    lint_cmd="ruff check .",
    test_cmd="pytest -q",
    coverage_cmd="pytest -q --cov=. --cov-report=term || true",
    coverage_format="pytest-cov",
    source_exts=(".py",),
    test_markers=("tests/", "_test.py", "conftest.py"),
    test_basename_prefixes=("test_",),
)

_TYPER_LAYOUT = Layout(
    description="Typer CLI package layout.",
    entries=(
        ("src/app/", "Application package (CLI entry point and commands)."),
        ("src/app/commands/", "One module per Typer command group."),
        ("src/app/core/", "Business logic, independent of the CLI layer."),
        ("tests/", "pytest unit and CLI integration tests."),
    ),
)
_GENERIC_LAYOUT = Layout(
    description="Generic Python CLI layout.",
    entries=(
        ("src/app/", "Application package."),
        ("tests/", "Tests."),
    ),
)

_PROMPT_VARS: Mapping[str, str] = MappingProxyType(
    {
        "app_kind": "command-line tools",
        "platform_selection": (
            "- **Python + Typer** — the only platform in this profile: a typed Python\n"
            "  CLI built with Typer. Select `python-typer`."
        ),
        "state_management_examples": (
            "e.g. typed dataclasses or a settings object passed explicitly; avoid "
            "global mutable state"
        ),
        "platform_ids": "`python-typer`",
        "path_examples": "`src/app/cli.py`, `tests/test_cli.py`",
        "scaffold_examples": "`pyproject.toml` with a `[project.scripts]` entry",
        "coder_extra_rules": "",
        "test_kind_union": "`unit`|`integration`",
        "widget_test_kind": "",
        "test_framework_conventions": (
            "- **Python / Typer** — pytest (+ pytest-cov). Test files live under\n"
            "  `tests/` as `test_*.py`; drive commands with `typer.testing.CliRunner`\n"
            "  and keep business logic testable without invoking the CLI."
        ),
    }
)

CLI_PROFILE = TargetProfile(
    id="cli",
    display_name="CLI",
    description="Command-line tools (Python + Typer).",
    platforms=(
        PlatformSpec(
            id="python-typer",
            label="Python + Typer",
            toolchain=_PY_TOOLCHAIN,
            test_kinds=("unit", "integration"),
            layout=_TYPER_LAYOUT,
            layout_aliases=("typer",),
        ),
    ),
    default_platform="python-typer",
    generic_layout=_GENERIC_LAYOUT,
    layout_priority=("python-typer",),
    security_catalog="cwe-top25",
    prompt_vars=_PROMPT_VARS,
    demo=DemoFixture(
        project_name="DemoCli",
        platform="python-typer",
        summary="A demo CLI tool scaffolded by the mock pipeline.",
        files={"src/app/cli.py": "# demo generated CLI entry point\n"},
        test_files={"tests/test_cli.py": "# demo test\n"},
    ),
)
