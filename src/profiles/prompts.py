"""Render agent system prompts from ``config/prompts/`` with profile variables.

Prompt files contain ``{{key}}`` placeholders; each profile supplies the values
in :attr:`TargetProfile.prompt_vars`. The mobile profile's values are the exact
passages the placeholders replaced, so mobile prompts render byte-identically
to the pre-profile files.
"""

from __future__ import annotations

import re
from typing import Mapping, Optional

from src.core.config import settings
from src.profiles.types import TargetProfile

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
_CACHE: dict[tuple[str, str, tuple[tuple[str, str], ...]], str] = {}


def _load_template(name: str) -> str:
    """Read ``config/prompts/{name}_system.md`` (text mode, UTF-8)."""
    path = settings.BASE_DIR / "config" / "prompts" / f"{name}_system.md"
    return path.read_text(encoding="utf-8")


def _substitute(template: str, values: Mapping[str, str]) -> str:
    """Replace every ``{{key}}`` in a single pass; unknown keys raise KeyError."""

    def _value(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(key)
        return values[key]

    return _PLACEHOLDER.sub(_value, template)


def render_prompt(
    name: str,
    profile: TargetProfile,
    extra: Optional[Mapping[str, str]] = None,
) -> str:
    """Render the ``name`` system prompt for ``profile``.

    Args:
        name: Prompt base name, e.g. ``"architect"`` for ``architect_system.md``.
        profile: Target profile whose ``prompt_vars`` fill the placeholders.
        extra: Optional additional/overriding variables (disables caching).

    Returns:
        The rendered prompt text.

    Raises:
        KeyError: If a placeholder has no value (the key is the exception arg).
    """
    if extra is not None:
        return _substitute(_load_template(name), {**profile.prompt_vars, **extra})
    key = (name, profile.id, tuple(sorted(profile.prompt_vars.items())))
    cached = _CACHE.get(key)
    if cached is None:
        cached = _substitute(_load_template(name), profile.prompt_vars)
        _CACHE[key] = cached
    return cached
