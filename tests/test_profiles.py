"""Tests for the TargetProfile package (mobile parity)."""

from __future__ import annotations

from pathlib import Path
from typing import get_args

import pytest

from src.profiles.registry import get_profile, list_profiles, profile_for_platform
from src.profiles.types import Platform, TargetProfile

_ROOT = Path(__file__).resolve().parent.parent


def test_get_profile_defaults_to_mobile() -> None:
    assert get_profile(None).id == "mobile"
    with pytest.raises(KeyError):
        get_profile("nope")


def test_mobile_platforms_and_default() -> None:
    mobile = get_profile("mobile")
    assert mobile.platform_ids() == (
        "react-native",
        "flutter",
        "native-ios",
        "native-android",
    )
    assert mobile.default_platform == "react-native"
    assert mobile.spec_for(None).id == "react-native"
    assert mobile.spec_for("bogus").id == "react-native"
    assert profile_for_platform("flutter").id == "mobile"


def test_mobile_toolchains_match_pre_sprint_values() -> None:
    mobile = get_profile("mobile")
    rn = mobile.spec_for("react-native").toolchain
    assert rn.image == "mobile-agent-node"
    assert rn.dockerfile == "docker/Dockerfile.node"
    assert rn.install_cmd == "npm install"
    assert rn.lint_cmd == "npm run lint --if-present"
    assert rn.test_cmd == "npm test --if-present"
    assert rn.coverage_cmd == "npm test -- --coverage --watchAll=false || true"
    fl = mobile.spec_for("flutter").toolchain
    assert fl.image == "mobile-agent-flutter"
    assert fl.dockerfile == "docker/Dockerfile.dart"
    assert fl.install_cmd == "flutter pub get"
    assert fl.lint_cmd == "flutter analyze"
    assert fl.test_cmd == "flutter test"
    assert fl.coverage_cmd == "flutter test --coverage || true"
    assert mobile.spec_for("native-ios").toolchain is rn
    assert mobile.spec_for("native-android").toolchain is rn
    for spec in mobile.platforms:
        tc = spec.toolchain
        assert tc.coverage_format == "default"
        assert tc.source_exts == (".ts", ".tsx", ".js", ".jsx", ".dart")
        assert tc.test_markers == (
            ".test.",
            ".spec.",
            "_test.",
            "/__tests__/",
            "/test/",
            "test/",
        )
        assert tc.test_basename_prefixes == ()


def test_mobile_layouts_and_signals_match_pre_sprint_values() -> None:
    mobile = get_profile("mobile")
    rn = mobile.spec_for("react-native")
    fl = mobile.spec_for("flutter")
    assert rn.layout is not None and fl.layout is not None
    assert rn.layout.description == "Feature-first React Native layout."
    assert rn.layout.entries == (
        ("src/features/", "Feature modules (screens + logic per feature)."),
        ("src/components/", "Shared, reusable UI components."),
        ("src/navigation/", "React Navigation stacks/tabs."),
        ("src/services/", "API clients and external integrations."),
        ("src/store/", "Global state (Redux Toolkit / Zustand) slices."),
        ("src/hooks/", "Reusable custom hooks."),
        ("src/utils/", "Pure helpers and formatters."),
        ("src/theme/", "Design tokens, colors, typography."),
    )
    assert fl.layout.description == "Feature-first Flutter layout (Clean Architecture)."
    assert fl.layout.entries == (
        ("lib/features/", "Feature modules (presentation + domain + data)."),
        ("lib/core/", "Cross-cutting concerns: errors, network, DI."),
        ("lib/shared/widgets/", "Reusable widgets."),
        ("lib/shared/theme/", "Theme, colors, typography."),
        ("lib/services/", "API clients and platform services."),
        ("lib/routing/", "go_router / navigation configuration."),
    )
    assert mobile.generic_layout.description == "Generic feature-first layout."
    assert mobile.generic_layout.entries == (
        ("src/features/", "Feature modules."),
        ("src/components/", "Shared UI components."),
        ("src/services/", "External integrations."),
        ("src/utils/", "Helpers."),
    )
    assert fl.signals == (
        "game", "gaming", "animation", "ar", "vr", "real-time", "realtime",
        "high performance", "performance-critical", "graphics", "60fps", "canvas",
    )  # fmt: skip
    assert rn.signals == (
        "e-commerce", "ecommerce", "shop", "store", "social", "feed", "chat",
        "content", "blog", "mvp", "marketplace", "booking", "delivery",
    )  # fmt: skip
    assert fl.layout_aliases == ("flutter",)
    assert rn.layout_aliases == ("react native",)
    assert mobile.layout_priority == ("flutter", "react-native")


def test_mobile_test_kinds() -> None:
    mobile = get_profile("mobile")
    assert mobile.spec_for("flutter").test_kinds == ("unit", "widget", "integration")
    for pid in ("react-native", "native-ios", "native-android"):
        assert mobile.spec_for(pid).test_kinds == ("unit", "integration")


def test_mobile_demo_fixture() -> None:
    demo = get_profile("mobile").demo
    assert demo.project_name == "DemoApp"
    assert demo.platform == "react-native"
    assert demo.summary == "A demo mobile app scaffolded by the mock pipeline."
    assert dict(demo.files) == {"src/App.tsx": "// demo generated component\n"}
    assert dict(demo.test_files) == {"src/App.test.tsx": "// demo test\n"}


def test_platform_literal_matches_registry() -> None:
    registered = {p for prof in list_profiles() for p in prof.platform_ids()}
    assert set(get_args(Platform)) == registered


def test_list_profiles_order() -> None:
    assert tuple(p.id for p in list_profiles()) == ("mobile", "web", "desktop", "cli")


@pytest.mark.parametrize("profile", list_profiles(), ids=lambda p: p.id)
def test_every_profile_is_well_formed(profile: TargetProfile) -> None:
    ids = profile.platform_ids()
    assert len(ids) >= 1
    assert profile.default_platform in ids
    assert all(pid in ids for pid in profile.layout_priority)
    assert profile.demo.platform in ids
    for spec in profile.platforms:
        assert (_ROOT / spec.toolchain.dockerfile).is_file()


def test_profile_for_platform() -> None:
    assert profile_for_platform("electron").id == "desktop"
    assert profile_for_platform("flutter").id == "mobile"
    assert profile_for_platform("react-vite").id == "web"
    assert profile_for_platform("python-typer").id == "cli"


def test_web_and_desktop_share_js_toolchain() -> None:
    web = get_profile("web").spec_for("react-vite")
    desktop = get_profile("desktop").spec_for("electron")
    assert web.toolchain is desktop.toolchain
    tc = web.toolchain
    assert tc.image == "mobile-agent-node"
    assert tc.dockerfile == "docker/Dockerfile.node"
    assert tc.install_cmd == "npm install"
    assert tc.lint_cmd == "npm run lint --if-present"
    assert tc.test_cmd == "npm test --if-present"
    assert (
        tc.coverage_cmd == "npx vitest run --coverage --coverage.reporter=text || true"
    )
    assert tc.coverage_format == "default"
    assert tc.source_exts == (".ts", ".tsx", ".js", ".jsx")
    assert tc.test_markers == (
        ".test.",
        ".spec.",
        "_test.",
        "/__tests__/",
        "/test/",
        "test/",
    )
    assert web.layout_aliases == ("react", "vite")
    assert desktop.layout_aliases == ("electron",)
    assert get_profile("web").layout_priority == ("react-vite",)
    assert get_profile("desktop").layout_priority == ("electron",)
    assert get_profile("web").security_catalog == "owasp-top10-2021"
    assert get_profile("desktop").security_catalog == "owasp-top10-2021"
    assert get_profile("web").demo.files.keys() == {"src/App.tsx"}
    assert get_profile("web").demo.test_files.keys() == {"src/App.test.tsx"}
    assert get_profile("desktop").demo.files.keys() == {"src/main.ts"}
    assert get_profile("desktop").demo.test_files.keys() == {"src/main.test.ts"}


def test_cli_toolchain_values() -> None:
    cli = get_profile("cli")
    spec = cli.spec_for("python-typer")
    tc = spec.toolchain
    assert tc.image == "mobile-agent-python"
    assert tc.dockerfile == "docker/Dockerfile.python"
    assert tc.install_cmd == 'pip install -q -e ".[dev]"'
    assert tc.lint_cmd == "ruff check ."
    assert tc.test_cmd == "pytest -q"
    assert tc.coverage_cmd == "pytest -q --cov=. --cov-report=term || true"
    assert tc.coverage_format == "pytest-cov"
    assert tc.source_exts == (".py",)
    assert tc.test_markers == ("tests/", "_test.py", "conftest.py")
    assert tc.test_basename_prefixes == ("test_",)
    assert spec.test_kinds == ("unit", "integration")
    assert spec.layout_aliases == ("typer",)
    assert cli.layout_priority == ("python-typer",)
    assert cli.security_catalog == "cwe-top25"
    assert cli.demo.files.keys() == {"src/app/cli.py"}
    assert cli.demo.test_files.keys() == {"tests/test_cli.py"}
