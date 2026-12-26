"""Command allow-list matching (N3), shared by the node gate and the hub.

A command is matched as one whole string after whitespace normalisation
(runs of whitespace, newlines included, collapse to one space; ends are
stripped) against ``fnmatch`` globs with :func:`fnmatch.fnmatchcase`:
case-sensitive on every OS, so a verdict never depends on the platform.

A glob such as ``git log*`` also matches ``git log; rm -rf .``. Callers that
grant something on a glob match (the node's read-listed commands, the hub's
``automatic_actions``) therefore first refuse any command for which
:func:`has_shell_metachar` holds: such a command is never allow-listed and
falls through to the normal, hub-decided path.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase

# Command separators, pipes, redirections, substitution and expansion in
# sh/bash and PowerShell: ``$`` (``$(...)``, ``${...}``, ``$env:``), PowerShell
# ``(...)``/``@(...)`` argument evaluation and ``{...}`` script blocks,
# backticks, and line breaks / NUL (checked on the raw text, before
# normalisation turns a newline into a space).
SHELL_METACHARS = frozenset(";&|<>`$(){}\n\r\x00")


def normalize_command(text: str) -> str:
    """Collapse every run of whitespace to one space and strip the ends."""
    return " ".join(text.split())


def has_shell_metachar(text: str) -> bool:
    """True if `text` (raw, not normalised) holds any shell metacharacter."""
    return any(ch in SHELL_METACHARS for ch in text)


def matches_any(globs: Iterable[str], normalized: str) -> bool:
    """True if the whole normalised command matches one of `globs`."""
    return any(fnmatchcase(normalized, g) for g in globs)
