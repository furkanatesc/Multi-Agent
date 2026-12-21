"""Desktop target profile (Electron + TypeScript)."""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from src.profiles.toolchains import JS_TOOLCHAIN
from src.profiles.types import (
    DemoFixture,
    Layout,
    PlatformSpec,
    TargetProfile,
)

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

# Spec §5.4: tests must run without a display, so logic stays out of Electron APIs.
_NO_DISPLAY_RULE = (
    "Keep testable logic out of Electron APIs: put business logic in plain "
    "TypeScript modules that never import `electron`, so tests run under Vitest "
    "without a display (no Xvfb, no GUI)."
)
_PROMPT_VARS: Mapping[str, str] = MappingProxyType(
    {
        "app_kind": "desktop applications",
        "platform_selection": (
            "- **Electron** — the only platform in this profile: a TypeScript desktop\n"
            "  app with main, preload and renderer processes. Select `electron`."
        ),
        "state_management_examples": (
            "e.g. Zustand or Redux Toolkit in the renderer, with typed IPC to the "
            "main process"
        ),
        "platform_ids": "`electron`",
        "path_examples": "`src/main/index.ts`, `src/renderer/App.tsx`",
        "scaffold_examples": "`package.json`, `tsconfig.json`, `electron-builder.yml`",
        "coder_extra_rules": "\n6. " + _NO_DISPLAY_RULE,
        "test_kind_union": "`unit`|`integration`",
        "widget_test_kind": "",
        "test_framework_conventions": (
            "- **Electron / TypeScript** — Vitest. Test files live next to source as\n"
            "  `*.test.ts(x)` or under `__tests__/`. Use `describe`/`it`/`expect`.\n"
            "- Never launch Electron in tests: mock the `electron` module and test "
            "the\n"
            "  plain TypeScript logic directly, so tests run without a display\n"
            "  (no Xvfb, no GUI)."
        ),
    }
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
    prompt_vars=_PROMPT_VARS,
    demo=DemoFixture(
        project_name="DemoDesktop",
        platform="electron",
        summary="A demo desktop app scaffolded by the mock pipeline.",
        files={"src/main.ts": "// demo generated main process\n"},
        test_files={"src/main.test.ts": "// demo test\n"},
    ),
)
