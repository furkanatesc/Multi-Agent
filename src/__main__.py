"""Minimal CLI runner for the multi-agent pipeline.

Wraps :func:`build_graph` so the pipeline can be invoked live with a prompt::

    python -m src --prompt "Build a todo list app" --platform react-native

This is a **developer / demo harness**, not the production API (Sprint 7). The
Reviewer, Deployer, and HITL gate are still stubs (Sprint 6/7), so a run
produces an ADR + source + generated tests but auto-PASSes review and
fake-deploys. It requires:

* a live LLM key in ``.env`` (Gemini / Anthropic / OpenAI), and
* a running **Docker daemon** — the inner self-fix loop hard-requires it to lint
  and test the generated code. Security/coverage tools degrade gracefully, but
  ``inner_loop_check`` will error without Docker.

The pieces here (``check_environment`` / ``run``) are kept small and importable
so they can be unit-tested without a live model.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from typing import Optional, Sequence, get_args
from uuid import uuid4

from langgraph.types import Command

from src.core.config import settings
from src.core.logging import logger
from src.db.session import get_memory_checkpointer
from src.integrations.docker_runner import DockerError, DockerRunner
from src.orchestrator.graph import build_graph
from src.orchestrator.state import (
    AgentResponse,
    Platform,
    ProfileId,
    UserRequest,
    build_response,
    create_initial_state,
)
from src.profiles.registry import get_profile


@dataclass(frozen=True)
class EnvReport:
    """Pre-flight readiness of the environment for a live run."""

    has_llm_key: bool
    docker_up: bool

    def blocking_error(self) -> Optional[str]:
        """Return a fatal-error message if the run cannot proceed, else None."""
        if not self.has_llm_key:
            return (
                "No LLM API key found in .env (need one of GEMINI/ANTHROPIC/"
                "OPENAI_API_KEY). A live run calls a real model."
            )
        return None

    def warnings(self) -> list[str]:
        """Return non-fatal warnings to print before running."""
        notes: list[str] = []
        if not self.docker_up:
            notes.append(
                "Docker daemon is not reachable — the inner self-fix loop "
                "(lint/test) will fail. Start Docker Desktop before running."
            )
        return notes


def check_environment() -> EnvReport:
    """Inspect API-key presence and Docker reachability (no side effects)."""
    has_key = any(
        (settings.GEMINI_API_KEY, settings.ANTHROPIC_API_KEY, settings.OPENAI_API_KEY)
    )
    try:
        DockerRunner()
        docker_up = True
    except DockerError:
        docker_up = False
    return EnvReport(has_llm_key=has_key, docker_up=docker_up)


def run(
    prompt: str,
    platform: Optional[Platform] = None,
    profile: ProfileId = "mobile",
) -> AgentResponse:
    """Invoke the full pipeline once and return the boundary response.

    The pipeline now contains HITL gates that pause the graph via ``interrupt``;
    this developer/demo runner **auto-approves** them so a single command still
    runs end-to-end. (The interactive approve/reject flow lives in the API.) A
    checkpointer is required for the pause/resume machinery — an in-memory saver
    is used here.

    Args:
        prompt: The natural-language app idea.
        platform: Optional target platform hint.
        profile: Target profile (defaults to mobile).

    Returns:
        The validated :class:`AgentResponse` snapshot of the final state.
    """
    graph = build_graph(checkpointer=get_memory_checkpointer())
    config = {"configurable": {"thread_id": str(uuid4())}}
    initial = create_initial_state(
        UserRequest(prompt=prompt, platform=platform, profile=profile)
    )
    logger.info("Pipeline run starting", platform=platform)

    result = graph.invoke(initial, config=config)
    while "__interrupt__" in result:
        gate = result["__interrupt__"][0].value.get("gate_type")
        logger.info("HITL gate auto-approved (CLI demo)", gate=gate)
        result = graph.invoke(Command(resume={"decision": "approve"}), config=config)

    return build_response(result)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse CLI arguments for the runner."""
    parser = argparse.ArgumentParser(
        prog="python -m src",
        description="Run the multi-agent mobile-app pipeline once on a prompt.",
    )
    parser.add_argument(
        "--prompt", "-p", required=True, help="Natural-language app idea/spec."
    )
    parser.add_argument(
        "--platform",
        choices=list(get_args(Platform)),
        default=None,
        help="Optional target platform hint.",
    )
    parser.add_argument(
        "--profile",
        choices=list(get_args(ProfileId)),
        default="mobile",
        help="Target profile (default: mobile).",
    )
    args = parser.parse_args(argv)
    if args.platform is not None:
        allowed = get_profile(args.profile).platform_ids()
        if args.platform not in allowed:
            parser.error(
                f"--platform '{args.platform}' is not valid for --profile "
                f"'{args.profile}' (expected one of {list(allowed)})"
            )
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point. Returns a process exit code."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    env = check_environment()
    error = env.blocking_error()
    if error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    for note in env.warnings():
        print(f"WARNING: {note}", file=sys.stderr)

    response = run(args.prompt, args.platform, args.profile)

    print("\n=== Pipeline result ===")
    print(f"status        : {response.status}")
    spec = response.architecture_spec
    platform = spec and spec.get("tech_stack", {}).get("platform")
    print(f"platform      : {platform}")
    print(f"security score: {response.security_score}")
    print(f"review        : {response.review_decision}")
    print(f"files         : {len(response.source_code)} generated")
    print(f"cost (USD)    : {response.total_cost_usd:.4f}")
    print(f"iterations    : {response.iteration_count}")
    if response.error:
        print(f"error         : {response.error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
