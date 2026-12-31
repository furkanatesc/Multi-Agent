"""Command allow-list helpers shared by the node gate and the hub (core)."""

from __future__ import annotations

import pytest

from src.orchestra.core.commands import (
    has_shell_metachar,
    matches_any,
    normalize_command,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("git status", "git status"),
        ("  git \t status \n", "git status"),
        ("a\r\nb", "a b"),
        ("", ""),
    ],
)
def test_normalize_command(raw: str, expected: str) -> None:
    assert normalize_command(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "a; b",
        "a & b",
        "a | b",
        "a > b",
        "a < b",
        "a `b`",
        "a $(b)",
        "a $b",
        "a\nb",
        "a\rb",
        "a (b)",
        "a {b}",
        "a\x00b",
    ],
)
def test_has_shell_metachar(raw: str) -> None:
    assert has_shell_metachar(raw)


def test_plain_commands_have_no_metachar() -> None:
    assert not has_shell_metachar("git log --oneline -5 -- src/app.py")


def test_matches_any_is_case_sensitive_whole_string() -> None:
    globs = ("git log*", "pytest")
    assert matches_any(globs, "git log --oneline")
    assert matches_any(globs, "pytest")
    assert not matches_any(globs, "pytest -q")
    assert not matches_any(globs, "Git log")
    assert not matches_any(globs, "sudo git log")
    assert not matches_any((), "anything")
