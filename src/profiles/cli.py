"""CLI target profile (Python + Typer)."""

from __future__ import annotations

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
    prompt_vars={},
    demo=DemoFixture(
        project_name="DemoCli",
        platform="python-typer",
        summary="A demo CLI tool scaffolded by the mock pipeline.",
        files={"src/app/cli.py": "# demo generated CLI entry point\n"},
        test_files={"tests/test_cli.py": "# demo test\n"},
    ),
)
