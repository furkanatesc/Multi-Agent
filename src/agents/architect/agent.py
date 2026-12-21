"""ArchitectAgent: produces a structured ADR document from a user request.

Built directly on :class:`BaseAgent` (LiteLLM + structured output) per the
project's #2 LLM-access decision — see ``agents/base.py``. The agent enriches the
prompt with a cheap keyword pre-analysis, asks the LLM for JSON matching
``ADRDocument``, validates it (with a lenient platform: a value outside the
profile is coerced to its default and logged, never a crash), and backfills a
default folder structure if the model omitted one. Prompt wording, platform
signals, layouts and the allowed platform set all come from the run's target
profile (``src/profiles``).
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Optional

from langchain_core.messages import AIMessage
from pydantic import Field, create_model

from src.agents.architect.schemas import ADRDocument, TechStack
from src.agents.architect.tools import analyze_requirements, default_folder_structure
from src.agents.base import BaseAgent
from src.core.logging import logger
from src.integrations.litellm_client import LiteLLMClient
from src.orchestrator.state import AgentState
from src.profiles import TargetProfile, get_profile
from src.profiles.prompts import render_prompt
from src.profiles.types import Platform


def _load_system_prompt(profile: Optional[TargetProfile] = None) -> str:
    """Render the Architect system prompt for ``profile`` (None -> mobile)."""
    return render_prompt("architect", profile or get_profile(None))


@lru_cache(maxsize=1)
def _adr_schema_json() -> str:
    """Compact JSON schema of ADRDocument, embedded in the user prompt."""
    return json.dumps(ADRDocument.model_json_schema())


@lru_cache(maxsize=1)
def _lenient_tech_stack_model() -> type[TechStack]:
    """``TechStack`` whose ``platform`` accepts any string (validation only)."""
    return create_model(
        "TechStack",
        __base__=TechStack,
        platform=(
            str,
            Field(description=TechStack.model_fields["platform"].description),
        ),
    )


@lru_cache(maxsize=1)
def _lenient_adr_model() -> type[ADRDocument]:
    """``ADRDocument`` whose ``tech_stack.platform`` accepts any string.

    Used only to *validate* the LLM reply, so a platform outside the global
    ``Platform`` literal can be coerced instead of failing the run; the strict
    ``ADRDocument`` schema is still the one shown to the model.
    """
    return create_model(
        "ADRDocument",
        __base__=ADRDocument,
        tech_stack=(
            _lenient_tech_stack_model(),
            Field(description="Selected technology stack."),
        ),
    )


class ArchitectAgent(BaseAgent):
    """Generates Architecture Decision Records for app requests."""

    name = "architect"
    model_route = "architect-model"

    def __init__(
        self,
        client: Optional[LiteLLMClient] = None,
        system_prompt: Optional[str] = None,
    ) -> None:
        super().__init__(client)
        self._prompt_override = system_prompt or None
        self._profile = get_profile(None)
        self._system_prompt = system_prompt or _load_system_prompt(self._profile)

    def use_profile(self, profile_id: Optional[str]) -> None:
        """Bind the agent to a target profile (prompt, signals, layouts).

        An explicit ``system_prompt`` passed to the constructor always wins.
        """
        self._profile = get_profile(profile_id)
        if self._prompt_override is None:
            self._system_prompt = _load_system_prompt(self._profile)

    # --- public API (per sprint plan) ------------------------------------- #

    def analyze_requirements(self, prompt: str) -> dict[str, Any]:
        """Cheap heuristic pre-analysis of the request (domain/platform hints)."""
        return analyze_requirements(prompt, self._profile)

    def select_tech_stack(
        self, prompt: str, platform_hint: Optional[str] = None
    ) -> tuple[TechStack, float]:
        """Ask the LLM for just the technology stack (focused sub-decision)."""
        messages = [
            {"role": "system", "content": self._system_prompt},
            {
                "role": "user",
                "content": (
                    f"Select ONLY the technology stack for this app.\n"
                    f"Request: {prompt}\n"
                    f"{self._hint_line(platform_hint, prompt, self._profile)}\n"
                    f"Return JSON matching this schema:\n"
                    f"{json.dumps(TechStack.model_json_schema())}"
                ),
            },
        ]
        raw, cost = self.complete_structured(messages, _lenient_tech_stack_model())
        data = raw.model_dump()
        data["platform"] = self._coerce_platform(raw.platform)
        return TechStack.model_validate(data), cost

    def generate_adr(
        self, prompt: str, platform_hint: Optional[str] = None
    ) -> tuple[ADRDocument, float]:
        """Generate and validate the full ADR document for a request.

        Returns the validated :class:`ADRDocument` and the incremental LLM cost.
        A platform outside the profile is coerced to the profile default (logged)
        first; then a default folder structure is backfilled, for the coerced
        platform, when the model returns none.
        """
        messages = [
            {"role": "system", "content": self._system_prompt},
            {
                "role": "user",
                "content": (
                    f"User request:\n{prompt}\n\n"
                    f"{self._hint_line(platform_hint, prompt, self._profile)}\n\n"
                    f"Return ONLY a JSON object matching this ADRDocument schema:\n"
                    f"{_adr_schema_json()}"
                ),
            },
        ]
        raw, cost = self.complete_structured(messages, _lenient_adr_model())
        data = raw.model_dump()
        data["tech_stack"]["platform"] = self._coerce_platform(raw.tech_stack.platform)
        doc = ADRDocument.model_validate(data)

        if not doc.folder_structure.entries:
            logger.info("Architect ADR missing folder structure; using default")
            doc.folder_structure = default_folder_structure(
                doc.tech_stack, self._profile
            )

        return doc, cost

    # --- graph node entry point ------------------------------------------- #

    def run(self, state: AgentState) -> dict[str, Any]:
        """Generate the ADR and return a partial state update for the graph."""
        self.use_profile(state.get("profile"))
        prompt = state.get("prompt", "") or ""
        platform_hint = state.get("platform")

        doc, cost = self.generate_adr(prompt, platform_hint)

        logger.info(
            "Architect produced ADR",
            project=doc.project_name,
            platform=doc.tech_stack.platform,
            pattern=doc.architecture_pattern,
        )
        return {
            "messages": [
                AIMessage(
                    content=f"[architect] ADR for '{doc.project_name}' "
                    f"({doc.tech_stack.platform}, {doc.architecture_pattern})",
                    name=self.name,
                )
            ],
            "architecture_spec": doc.model_dump(),
            "platform": doc.tech_stack.platform,
            "total_cost_usd": cost,
            "iteration_count": 1,
            "status": "coding",
            "next_agent": "coder",
        }

    # --- helpers ---------------------------------------------------------- #

    def _coerce_platform(self, chosen: str) -> Platform:
        """Map the LLM's platform into the profile's set (default if foreign).

        Foreign covers both another profile's platform and a value outside the
        global ``Platform`` literal (e.g. ``"react"``); either is logged.
        """
        for platform in self._profile.platform_ids():
            if platform == chosen:
                return platform
        logger.warning(
            "Architect chose a platform outside the profile; coercing to default",
            profile=self._profile.id,
            chosen=chosen,
            coerced=self._profile.default_platform,
        )
        return self._profile.default_platform

    def _hint_line(
        self,
        platform_hint: Optional[str],
        prompt: str,
        profile: Optional[TargetProfile] = None,
    ) -> str:
        """Build an advisory hint line from an explicit hint + heuristic analysis.

        Precedence: explicit hint, then the heuristic suggestion, then the
        profile's default platform when the profile offers exactly one.
        """
        prof = profile or self._profile
        analysis = analyze_requirements(prompt, prof)
        suggested = platform_hint or analysis.get("suggested_platform")
        if not suggested and len(prof.platforms) == 1:
            suggested = prof.default_platform
        if suggested:
            return f"Advisory platform hint (not binding): {suggested}."
        return "No platform hint; choose the best fit and justify it."
