"""Deterministic helper tools for the Architect agent.

Under the project's #2 LLM-access decision the Architect does not run a
``create_react_agent`` tool-loop, so these are plain, well-typed helper
functions (not LangChain ``@tool`` objects) that the agent calls directly:

* :func:`analyze_requirements` — cheap keyword heuristic that pre-classifies the
  request (per-platform signals + a platform hint) to enrich the LLM prompt.
* :func:`default_folder_structure` — deterministic baseline project layout per
  framework, used as a fallback when the LLM omits the folder structure.

All platform knowledge (signals, layouts, aliases, precedence) comes from the
target profile (``src/profiles``).
"""

from __future__ import annotations

from typing import Optional

from src.agents.architect.schemas import FolderEntry, FolderStructure, TechStack
from src.profiles.types import Layout, Platform, TargetProfile


def analyze_requirements(prompt: str, profile: TargetProfile) -> dict[str, object]:
    """Heuristically pre-analyze a user request before the LLM call.

    Args:
        prompt: The raw natural-language request.
        profile: The run's target profile (supplies per-platform signals).

    Returns:
        A dict with ``suggested_platform`` (the unique platform with the most
        signal hits, or ``None`` on a tie / no hits) plus a
        ``<platform>_signals`` list of matched keywords for every platform that
        defines signals — surfaced to the LLM as context, never as an override.
    """
    text = prompt.lower()
    hits: dict[Platform, list[str]] = {
        spec.id: [kw for kw in spec.signals if kw in text]
        for spec in profile.platforms
        if spec.signals
    }

    suggested: Optional[Platform] = None
    if hits:
        best = max(len(found) for found in hits.values())
        leaders = [pid for pid, found in hits.items() if len(found) == best]
        if best > 0 and len(leaders) == 1:
            suggested = leaders[0]

    result: dict[str, object] = {"suggested_platform": suggested}
    for pid, found in hits.items():
        result[f"{pid.replace('-', '_')}_signals"] = found
    return result


def _layout_for(tech_stack: TechStack, profile: TargetProfile) -> Layout:
    """Pick the first platform layout (in profile precedence) matching the stack."""
    framework = tech_stack.framework.lower()
    for pid in profile.layout_priority:
        spec = next((s for s in profile.platforms if s.id == pid), None)
        if spec is None:
            raise ValueError(
                f"layout_priority platform '{pid}' is not defined in "
                f"profile '{profile.id}'"
            )
        if spec.layout is None:
            continue
        if tech_stack.platform == pid or any(
            alias in framework for alias in spec.layout_aliases
        ):
            return spec.layout
    return profile.generic_layout


def default_folder_structure(
    tech_stack: TechStack, profile: TargetProfile
) -> FolderStructure:
    """Return a sensible baseline layout for the chosen framework.

    Used as a fallback when the LLM returns no folder structure, so the ADR is
    never missing this section. Platforms are tried in
    ``profile.layout_priority`` order; no match -> ``profile.generic_layout``.
    """
    layout = _layout_for(tech_stack, profile)
    return FolderStructure(
        description=layout.description,
        entries=[
            FolderEntry(path=path, purpose=purpose) for path, purpose in layout.entries
        ],
    )
