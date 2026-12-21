"""Toolchains shared by more than one target profile."""

from __future__ import annotations

from src.profiles.types import Toolchain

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
