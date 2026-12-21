"""Helpers for the Test Generator agent.

* ``analyze_code_structure_tool`` — Docker-free heuristic that splits the file
  map into testable source vs. existing tests and summarizes it for the prompt.
* ``run_coverage_tool`` — runs the platform's test+coverage command inside the
  inner-loop toolchain image via :class:`DockerRunner` and best-effort parses the
  reported line-coverage percentage. Degrades gracefully when Docker is down.

The coverage toolchain (image, commands, source/test file rules, coverage format)
is supplied by the target profile (``src/profiles``) as a :class:`Toolchain`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.core.logging import logger
from src.integrations.docker_runner import DockerError, DockerRunner
from src.profiles.types import CoverageFormat, Toolchain

_NUM = re.compile(r"\d+(?:\.\d+)?")
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*%")


@dataclass(frozen=True)
class CodeStructure:
    """Result of the (Docker-free) source/test split analysis."""

    source_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        """A short human/LLM-readable description of what needs testing."""
        if not self.source_files and not self.test_files:
            return "No source files found to test."
        lines = [
            f"{len(self.source_files)} source file(s) to cover; "
            f"{len(self.test_files)} existing test file(s)."
        ]
        for path in self.source_files:
            lines.append(f"- source: {path}")
        for path in self.test_files:
            lines.append(f"- existing test: {path}")
        return "\n".join(lines)


@dataclass(frozen=True)
class CoverageResult:
    """Outcome of a Docker coverage run."""

    available: bool
    percent: float
    output: str


def _is_test_file(path: str, toolchain: Toolchain) -> bool:
    """True when a path looks like an existing test file for ``toolchain``."""
    normalized = path.replace("\\", "/")
    if any(marker in normalized for marker in toolchain.test_markers):
        return True
    basename = normalized.rsplit("/", 1)[-1]
    prefixes = toolchain.test_basename_prefixes
    return bool(prefixes) and basename.startswith(prefixes)


def analyze_code_structure_tool(
    files: dict[str, str], toolchain: Toolchain
) -> CodeStructure:
    """Split ``files`` into testable source vs. existing tests (Docker-free)."""
    source: list[str] = []
    tests: list[str] = []
    for path in sorted(files):
        if not path.endswith(toolchain.source_exts):
            continue
        (tests if _is_test_file(path, toolchain) else source).append(path)
    return CodeStructure(source_files=source, test_files=tests)


def parse_coverage_percent(output: str, fmt: CoverageFormat = "default") -> float:
    """Best-effort parse of a line-coverage percentage from tool output.

    Prefers a Jest-style ``All files`` summary row (whose data columns carry no
    ``%`` sign) and takes its first metric. Otherwise falls back to the first
    explicit ``NN%`` token. Returns ``0.0`` when no number is present.

    With ``fmt="pytest-cov"`` the last ``NN%`` on the first line starting with
    ``TOTAL`` is used (``0.0`` when there is no such line).
    """
    if fmt == "pytest-cov":
        for line in output.splitlines():
            if line.startswith("TOTAL"):
                pcts = _PCT.findall(line)
                return float(pcts[-1]) if pcts else 0.0
        return 0.0
    for line in output.splitlines():
        if "All files" in line:
            nums = _NUM.findall(line)
            if nums:
                return float(nums[0])
    nums = _PCT.findall(output)
    return float(nums[0]) if nums else 0.0


def run_coverage_tool(
    runner: DockerRunner, files: dict[str, str], toolchain: Toolchain
) -> CoverageResult:
    """Run the profile's test+coverage command and parse the percentage.

    Args:
        runner: A :class:`DockerRunner` (the agent passes one only when Docker
            is reachable).
        files: The full ``{path: content}`` map (source + generated tests).
        toolchain: The profile toolchain (image, commands, coverage format).

    Returns:
        A :class:`CoverageResult`; ``available=False`` if Docker errors out.
    """
    try:
        runner.ensure_image(toolchain.image, toolchain.dockerfile)
        result = runner.run_command(
            files,
            image=toolchain.image,
            command=toolchain.coverage_cmd,
            install_cmd=toolchain.install_cmd,
        )
        percent = parse_coverage_percent(result.output, toolchain.coverage_format)
        logger.info("Coverage run complete", image=toolchain.image, percent=percent)
        return CoverageResult(available=True, percent=percent, output=result.output)
    except DockerError as exc:
        logger.warning("Coverage unavailable (Docker down)", error=str(exc))
        return CoverageResult(available=False, percent=0.0, output="")
