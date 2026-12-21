"""Mobile target profile (React Native, Flutter, native iOS/Android)."""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from src.profiles.types import (
    DemoFixture,
    Layout,
    PlatformSpec,
    TargetProfile,
    Toolchain,
)

_SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".dart")
_TEST_MARKERS = (".test.", ".spec.", "_test.", "/__tests__/", "/test/", "test/")

# Node toolchain covers react-native; native-ios/native-android reuse it because
# there is no native toolchain yet.
_NODE = Toolchain(
    image="mobile-agent-node",
    dockerfile="docker/Dockerfile.node",
    install_cmd="npm install",
    lint_cmd="npm run lint --if-present",
    test_cmd="npm test --if-present",
    coverage_cmd="npm test -- --coverage --watchAll=false || true",
    coverage_format="default",
    source_exts=_SOURCE_EXTS,
    test_markers=_TEST_MARKERS,
)
_FLUTTER = Toolchain(
    image="mobile-agent-flutter",
    dockerfile="docker/Dockerfile.dart",
    install_cmd="flutter pub get",
    lint_cmd="flutter analyze",
    test_cmd="flutter test",
    coverage_cmd="flutter test --coverage || true",
    coverage_format="default",
    source_exts=_SOURCE_EXTS,
    test_markers=_TEST_MARKERS,
)

_RN_LAYOUT = Layout(
    description="Feature-first React Native layout.",
    entries=(
        ("src/features/", "Feature modules (screens + logic per feature)."),
        ("src/components/", "Shared, reusable UI components."),
        ("src/navigation/", "React Navigation stacks/tabs."),
        ("src/services/", "API clients and external integrations."),
        ("src/store/", "Global state (Redux Toolkit / Zustand) slices."),
        ("src/hooks/", "Reusable custom hooks."),
        ("src/utils/", "Pure helpers and formatters."),
        ("src/theme/", "Design tokens, colors, typography."),
    ),
)
_FLUTTER_LAYOUT = Layout(
    description="Feature-first Flutter layout (Clean Architecture).",
    entries=(
        ("lib/features/", "Feature modules (presentation + domain + data)."),
        ("lib/core/", "Cross-cutting concerns: errors, network, DI."),
        ("lib/shared/widgets/", "Reusable widgets."),
        ("lib/shared/theme/", "Theme, colors, typography."),
        ("lib/services/", "API clients and platform services."),
        ("lib/routing/", "go_router / navigation configuration."),
    ),
)
_GENERIC_LAYOUT = Layout(
    description="Generic feature-first layout.",
    entries=(
        ("src/features/", "Feature modules."),
        ("src/components/", "Shared UI components."),
        ("src/services/", "External integrations."),
        ("src/utils/", "Helpers."),
    ),
)

_FLUTTER_SIGNALS = (
    "game", "gaming", "animation", "ar", "vr", "real-time", "realtime",
    "high performance", "performance-critical", "graphics", "60fps", "canvas",
)  # fmt: skip
_REACT_NATIVE_SIGNALS = (
    "e-commerce", "ecommerce", "shop", "store", "social", "feed", "chat",
    "content", "blog", "mvp", "marketplace", "booking", "delivery",
)  # fmt: skip

# Prompt passages (verbatim from the pre-profile prompts: mobile parity).
_PROMPT_VARS: Mapping[str, str] = MappingProxyType(
    {
        "app_kind": "mobile applications",
        "platform_selection": (
            "- **React Native** — content, social, e-commerce, marketplace, "
            "booking/delivery,\n"
            "  and MVP/time-to-market apps where a shared JS ecosystem and fast "
            "iteration win.\n"
            "- **Flutter** — performance-critical, animation/graphics-heavy, gaming, "
            "AR/VR, or\n"
            "  pixel-perfect custom-UI apps where a compiled engine and rich "
            "rendering win.\n"
            "- **Native (iOS/Android)** — only when deep platform-specific "
            "capabilities or\n"
            "  strict performance/hardware requirements clearly demand it."
        ),
        "state_management_examples": (
            "e.g. Redux Toolkit or Zustand for React Native; "
            "Riverpod or Bloc for Flutter"
        ),
        "platform_ids": "`react-native`, `flutter`,\n  `native-ios`, `native-android`",
        "path_examples": "`src/App.tsx`, `lib/main.dart`",
        "scaffold_examples": "`package.json` / `pubspec.yaml`",
        "coder_extra_rules": "",
        "test_kind_union": "`unit`|`widget`|`integration`",
        "widget_test_kind": (
            "- **widget** — UI component/widget rendering and interaction (Flutter "
            "widget\n"
            "  tests; component tests for React Native).\n"
        ),
        "test_framework_conventions": (
            "- **React Native / TypeScript** — Jest + React Native Testing Library. "
            "Test\n"
            "  files live next to source as `*.test.ts(x)` or under `__tests__/`. Use\n"
            "  `describe`/`it`/`expect`; mock native modules and network calls.\n"
            "- **Flutter / Dart** — `flutter_test` (and `integration_test` for flows). "
            "Test\n"
            "  files under `test/` ending in `_test.dart`; use `testWidgets` for "
            "widget tests."
        ),
    }
)

MOBILE_PROFILE = TargetProfile(
    id="mobile",
    display_name="Mobile app",
    description="Cross-platform and native mobile applications.",
    platforms=(
        PlatformSpec(
            id="react-native",
            label="React Native",
            toolchain=_NODE,
            test_kinds=("unit", "integration"),
            layout=_RN_LAYOUT,
            layout_aliases=("react native",),
            signals=_REACT_NATIVE_SIGNALS,
        ),
        PlatformSpec(
            id="flutter",
            label="Flutter",
            toolchain=_FLUTTER,
            test_kinds=("unit", "widget", "integration"),
            layout=_FLUTTER_LAYOUT,
            layout_aliases=("flutter",),
            signals=_FLUTTER_SIGNALS,
        ),
        PlatformSpec(
            id="native-ios",
            label="Native iOS",
            toolchain=_NODE,
            test_kinds=("unit", "integration"),
        ),
        PlatformSpec(
            id="native-android",
            label="Native Android",
            toolchain=_NODE,
            test_kinds=("unit", "integration"),
        ),
    ),
    default_platform="react-native",
    generic_layout=_GENERIC_LAYOUT,
    layout_priority=("flutter", "react-native"),
    security_catalog="owasp-mobile-2024",
    prompt_vars=_PROMPT_VARS,
    demo=DemoFixture(
        project_name="DemoApp",
        platform="react-native",
        summary="A demo mobile app scaffolded by the mock pipeline.",
        files={"src/App.tsx": "// demo generated component\n"},
        test_files={"src/App.test.tsx": "// demo test\n"},
    ),
)
