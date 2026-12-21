"""Core data types for pluggable target profiles (mobile/web/desktop/cli)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping, Optional

ProfileId = Literal["mobile", "web", "desktop", "cli"]
"""Identifier of a target profile (application family)."""

Platform = Literal[
    "react-native",
    "flutter",
    "native-ios",
    "native-android",
    "react-vite",
    "electron",
    "python-typer",
]
"""Supported target platforms across all profiles."""

CatalogId = Literal["owasp-mobile-2024", "owasp-top10-2021", "cwe-top25"]
"""Security checklist catalog identifiers."""

TestKindId = Literal["unit", "widget", "integration"]
"""Kinds of generated tests a platform asks for (widget ≈ component/UI tests)."""

CoverageFormat = Literal["default", "pytest-cov"]
"""How coverage output is parsed."""


@dataclass(frozen=True)
class Toolchain:
    """Container image plus the command set used to lint/test/cover a platform."""

    image: str
    dockerfile: str
    install_cmd: str
    lint_cmd: str
    test_cmd: str
    coverage_cmd: str
    coverage_format: CoverageFormat
    source_exts: tuple[str, ...]
    test_markers: tuple[str, ...]
    test_basename_prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Layout:
    """A baseline folder layout: description plus (path, purpose) entries."""

    description: str
    entries: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class PlatformSpec:
    """Everything profile-specific about one platform."""

    id: Platform
    label: str
    toolchain: Toolchain
    test_kinds: tuple[TestKindId, ...]
    layout: Optional[Layout] = None
    layout_aliases: tuple[str, ...] = ()
    signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class DemoFixture:
    """Canned outputs used by the mock/demo pipeline."""

    project_name: str
    platform: Platform
    summary: str
    files: Mapping[str, str]
    test_files: Mapping[str, str]


@dataclass(frozen=True)
class TargetProfile:
    """A pluggable application family (mobile, web, desktop, cli)."""

    id: ProfileId
    display_name: str
    description: str
    platforms: tuple[PlatformSpec, ...]
    default_platform: Platform
    generic_layout: Layout
    layout_priority: tuple[Platform, ...]
    security_catalog: CatalogId
    prompt_vars: Mapping[str, str]
    demo: DemoFixture

    def platform_ids(self) -> tuple[Platform, ...]:
        """Return the ids of all platforms in this profile, in order."""
        return tuple(p.id for p in self.platforms)

    def spec_for(self, platform: Optional[str]) -> PlatformSpec:
        """Return the spec for ``platform``; unknown/None -> default platform."""
        for spec in self.platforms:
            if spec.id == platform:
                return spec
        for spec in self.platforms:
            if spec.id == self.default_platform:
                return spec
        raise KeyError(self.default_platform)
