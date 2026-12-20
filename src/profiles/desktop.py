"""Desktop target profile (Electron + TypeScript)."""

from __future__ import annotations

from src.profiles.types import (
    DemoFixture,
    Layout,
    PlatformSpec,
    TargetProfile,
)
from src.profiles.web import JS_TOOLCHAIN

_ELECTRON_LAYOUT = Layout(
    description="Electron layout with main, preload and renderer processes.",
    entries=(
        ("src/main/", "Main process (windows, lifecycle, IPC handlers)."),
        ("src/preload/", "Preload scripts exposing a safe bridge API."),
        ("src/renderer/", "Renderer UI code."),
        ("src/shared/", "Types and constants shared across processes."),
    ),
)
_GENERIC_LAYOUT = Layout(
    description="Generic desktop layout.",
    entries=(
        ("src/main/", "Main process."),
        ("src/renderer/", "UI code."),
        ("src/shared/", "Shared types."),
    ),
)

DESKTOP_PROFILE = TargetProfile(
    id="desktop",
    display_name="Desktop",
    description="Cross-platform desktop applications (Electron + TypeScript).",
    platforms=(
        PlatformSpec(
            id="electron",
            label="Electron",
            toolchain=JS_TOOLCHAIN,
            test_kinds=("unit", "integration"),
            layout=_ELECTRON_LAYOUT,
            layout_aliases=("electron",),
        ),
    ),
    default_platform="electron",
    generic_layout=_GENERIC_LAYOUT,
    layout_priority=("electron",),
    security_catalog="owasp-top10-2021",
    prompt_vars={},
    demo=DemoFixture(
        project_name="DemoDesktop",
        platform="electron",
        summary="A demo desktop app scaffolded by the mock pipeline.",
        files={"src/main.ts": "// demo generated main process\n"},
        test_files={"src/main.test.ts": "// demo test\n"},
    ),
)
