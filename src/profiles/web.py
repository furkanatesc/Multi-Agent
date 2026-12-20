"""Web target profile (React + Vite + TypeScript)."""

from __future__ import annotations

from src.profiles.types import (
    DemoFixture,
    Layout,
    PlatformSpec,
    TargetProfile,
    Toolchain,
)

# Node toolchain shared by the web (react-vite) and desktop (electron) profiles.
JS_TOOLCHAIN = Toolchain(
    image="mobile-agent-node",
    dockerfile="docker/Dockerfile.node",
    install_cmd="npm install",
    lint_cmd="npm run lint --if-present",
    test_cmd="npm test --if-present",
    coverage_cmd="npx vitest run --coverage --coverage.reporter=text || true",
    coverage_format="default",
    source_exts=(".ts", ".tsx", ".js", ".jsx"),
    test_markers=(".test.", ".spec.", "_test.", "/__tests__/", "/test/", "test/"),
)

_VITE_LAYOUT = Layout(
    description="Feature-first React + Vite layout.",
    entries=(
        ("src/features/", "Feature modules (components + logic per feature)."),
        ("src/components/", "Shared, reusable UI components."),
        ("src/pages/", "Route-level page components."),
        ("src/services/", "API clients and external integrations."),
        ("src/hooks/", "Reusable custom hooks."),
        ("src/utils/", "Pure helpers and formatters."),
    ),
)
_GENERIC_LAYOUT = Layout(
    description="Generic feature-first web layout.",
    entries=(
        ("src/features/", "Feature modules."),
        ("src/components/", "Shared UI components."),
        ("src/services/", "External integrations."),
        ("src/utils/", "Helpers."),
    ),
)

_PROMPT_VARS = {
    "app_kind": "web applications",
    "platform_selection": (
        "- **React + Vite** — the only platform in this profile: a TypeScript\n"
        "  single-page app built with Vite. Select `react-vite`."
    ),
    "state_management_examples": (
        "e.g. Zustand or Redux Toolkit for client state; TanStack Query for "
        "server state"
    ),
    "platform_ids": "`react-vite`",
    "path_examples": "`src/App.tsx`, `src/main.tsx`",
    "scaffold_examples": "`package.json`, `vite.config.ts`, `index.html`",
    "coder_extra_rules": "",
    "widget_test_kind": "",
    "test_framework_conventions": (
        "- **React + Vite / TypeScript** — Vitest + React Testing Library (jsdom).\n"
        "  Test files live next to source as `*.test.ts(x)` or under `__tests__/`.\n"
        "  Use `describe`/`it`/`expect`; mock network calls."
    ),
}

WEB_PROFILE = TargetProfile(
    id="web",
    display_name="Web",
    description="Browser-based web applications (React + Vite + TypeScript).",
    platforms=(
        PlatformSpec(
            id="react-vite",
            label="React + Vite",
            toolchain=JS_TOOLCHAIN,
            test_kinds=("unit", "integration"),
            layout=_VITE_LAYOUT,
            layout_aliases=("react", "vite"),
        ),
    ),
    default_platform="react-vite",
    generic_layout=_GENERIC_LAYOUT,
    layout_priority=("react-vite",),
    security_catalog="owasp-top10-2021",
    prompt_vars=_PROMPT_VARS,
    demo=DemoFixture(
        project_name="DemoWeb",
        platform="react-vite",
        summary="A demo web app scaffolded by the mock pipeline.",
        files={"src/App.tsx": "// demo generated component\n"},
        test_files={"src/App.test.tsx": "// demo test\n"},
    ),
)
