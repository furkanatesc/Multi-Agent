# Sprint 9 — TargetProfile Implementation Plan

> **Status:** Approved by user 2026-12-20 (incl. EVA-UI / React 19 / `modern` theme amendment).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Route every mobile-specific lookup through a pluggable `TargetProfile` so the same pipeline builds mobile, web, desktop and CLI projects. Ship them in demo mode first, then validate them with real runs.

**Architecture:** A new `src/profiles/` package holds typed, frozen profile definitions and a registry. It imports nothing from `agents`/`orchestrator`. Agents, the inner loop, test generation, security, the demo graph, the API, the CLI and the dashboard ask the registry for the profile. They no longer use private platform tables. Prompts become `{{placeholder}}` templates filled from the profile. Mobile's values are the verbatim passages removed from today's prompts, so mobile output stays byte-identical.

**Tech Stack:** Python 3.12, Pydantic v2, LangGraph, FastAPI, Alembic, pytest; React 19 + Vite + TS + **EVA-UI** (shadcn registry, `modern` theme) for the dashboard (migrated from Vue 3 in Task B0, user decision 2026-12-20); Docker images `mobile-agent-node` / `mobile-agent-flutter` / new `mobile-agent-python`.

**Spec:** `docs/superpowers/specs/2026-10-19-s9-target-profiles-design.md`

## Global Constraints

- Profiles: `mobile`, `web`, `desktop`, `cli`. The profile defaults to `mobile` when omitted (API, CLI, state).
- Platforms: mobile = `react-native`, `flutter`, `native-ios`, `native-android` (default `react-native`); web = `react-vite`; desktop = `electron`; cli = `python-typer`.
- Stacks: web = React + Vite + TS, ESLint/Vitest. Desktop = Electron + TS, ESLint/Vitest with no GUI in the container. CLI = Python + Typer, Ruff/pytest + pytest-cov.
- Security catalogs: mobile `owasp-mobile-2024` (unchanged); web + desktop `owasp-top10-2021`; cli `cwe-top25`. `compute_score` / `has_critical` / severity weights are unchanged and shared.
- **Mobile parity is an anti-goal-level rule.** RN/Flutter toolchains, layouts, signals, prompts and OWASP Mobile scoring must stay identical. Existing tests may change only mechanically (imports, signatures, the `owasp_id`→`category_id` rename).
- No `if profile == ...` branches outside `src/profiles/`. Consumers read profile data.
- Image tags keep the `mobile-agent-*` prefix (rename is a non-goal).
- Every task: `pytest` green, `mypy src/ --strict` clean, `ruff check .` + `ruff format --check` clean on changed files.
- Branches off `develop`: `feature/s9a-profiles-core` (PR-A), `feature/s9b-profiles-dashboard` (PR-B), `feature/s9c-real-runs` (PR-C). CHANGELOG `[Unreleased]` updated in each PR. Push/PR/merge are **user-gated**.

## Review Focus

1. **Profile/platform mismatch** (`profile=web, platform=flutter`) → 422 at the API and a clean error at the CLI, never a silent run. *(Task A3)*
2. **LLM returns a platform outside the chosen profile** → coerced to the profile default with a warning; the run continues. *(Task A5)*
3. **Python file classification**: `tests/test_cli.py` and `src/pkg/test_utils.py` are tests; `src/pkg/latest_utils.py` is source. *(Task A4)*
4. **pytest-cov output** with per-file `%` lines before `TOTAL` → the TOTAL value is used. *(Task A4)*
5. **Old clients** posting without `profile` → treated as mobile, same behavior as before. *(Task A3)* `requirements.txt` with comments, `-r`, blank lines and env markers produces no false "unpinned" notes. *(Task A6)*

---

## PR-A — Profile core (`feature/s9a-profiles-core`)

### Task A1: Profile types, registry, mobile profile (parity)

**Files:**
- Create: `src/profiles/__init__.py`, `src/profiles/types.py`, `src/profiles/registry.py`, `src/profiles/mobile.py`
- Modify: `src/orchestrator/state.py:28` (re-export `Platform`, add `ProfileId`)
- Test: `tests/test_profiles.py`

**Interfaces:**
- Produces (in `src/profiles/types.py`):
  - `ProfileId = Literal["mobile", "web", "desktop", "cli"]`
  - `Platform = Literal["react-native", "flutter", "native-ios", "native-android", "react-vite", "electron", "python-typer"]`
  - `CatalogId = Literal["owasp-mobile-2024", "owasp-top10-2021", "cwe-top25"]`
  - `CoverageFormat = Literal["default", "pytest-cov"]`
  - `@dataclass(frozen=True) Toolchain(image: str, dockerfile: str, install_cmd: str, lint_cmd: str, test_cmd: str, coverage_cmd: str, coverage_format: CoverageFormat, source_exts: tuple[str, ...], test_markers: tuple[str, ...], test_basename_prefixes: tuple[str, ...] = ())`
  - `@dataclass(frozen=True) Layout(description: str, entries: tuple[tuple[str, str], ...])`
  - `@dataclass(frozen=True) PlatformSpec(id: Platform, label: str, toolchain: Toolchain, test_kinds: tuple[str, ...], layout: Optional[Layout] = None, layout_aliases: tuple[str, ...] = (), signals: tuple[str, ...] = ())`
  - `@dataclass(frozen=True) DemoFixture(project_name: str, platform: Platform, summary: str, files: Mapping[str, str], test_files: Mapping[str, str])`
  - `@dataclass(frozen=True) TargetProfile(id: ProfileId, display_name: str, description: str, platforms: tuple[PlatformSpec, ...], default_platform: Platform, generic_layout: Layout, layout_priority: tuple[Platform, ...], security_catalog: CatalogId, prompt_vars: Mapping[str, str], demo: DemoFixture)` with methods `platform_ids() -> tuple[Platform, ...]`, `spec_for(platform: Optional[str]) -> PlatformSpec` (unknown/None → default platform's spec)
- Produces (in `src/profiles/registry.py`): `get_profile(profile_id: Optional[str]) -> TargetProfile` (None → mobile; unknown → `KeyError`), `list_profiles() -> tuple[TargetProfile, ...]` (order mobile, web, desktop, cli), `profile_for_platform(platform: str) -> TargetProfile`.
- `src/orchestrator/state.py` keeps exporting `Platform` (now imported from `src.profiles.types`) and exports `ProfileId`. **`src/profiles` must not import from `src.agents` or `src.orchestrator`.**

In this task the registry holds **only mobile**. A2 adds the other three.

- [ ] **Step 1: Write failing tests** in `tests/test_profiles.py`:
  - `test_get_profile_defaults_to_mobile`: `get_profile(None).id == "mobile"`. `get_profile("nope")` raises `KeyError`.
  - `test_mobile_platforms_and_default`: `platform_ids() == ("react-native", "flutter", "native-ios", "native-android")`, `default_platform == "react-native"`.
  - `test_mobile_toolchains_match_pre_sprint_values`: the RN spec toolchain has image `mobile-agent-node`, dockerfile `docker/Dockerfile.node`, install `npm install`, lint `npm run lint --if-present`, test `npm test --if-present`, coverage `npm test -- --coverage --watchAll=false || true`. Flutter has `mobile-agent-flutter`, `docker/Dockerfile.dart`, `flutter pub get`, `flutter analyze`, `flutter test`, `flutter test --coverage || true`. `native-ios`/`native-android` toolchain `is` the RN toolchain object. All mobile toolchains: `coverage_format == "default"`, `source_exts == (".ts", ".tsx", ".js", ".jsx", ".dart")`, `test_markers == (".test.", ".spec.", "_test.", "/__tests__/", "/test/", "test/")`, `test_basename_prefixes == ()`.
  - `test_mobile_layouts_and_signals_match_pre_sprint_values`: RN/Flutter `Layout.entries` and descriptions equal the `_RN_LAYOUT`/`_FLUTTER_LAYOUT`/`_GENERIC_LAYOUT` tuples and the three description strings currently in `src/agents/architect/tools.py`. Signals equal `_REACT_NATIVE_SIGNALS`/`_FLUTTER_SIGNALS`. `layout_aliases`: flutter `("flutter",)`, RN `("react native",)`. `layout_priority == ("flutter", "react-native")`. Copy the literal values into the test; do not import them from `tools.py`, which A5 deletes.
  - `test_mobile_test_kinds`: flutter `("unit", "widget", "integration")`, others `("unit", "integration")`.
  - `test_platform_literal_matches_registry`: `set(get_args(Platform)) == {p for prof in list_profiles() for p in prof.platform_ids()}`. This fails until A2 because the literal already lists all 7. Mark it `xfail(strict=True)` here and remove the marker in A2.
- [ ] **Step 2:** `pytest tests/test_profiles.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement `types.py`, `mobile.py` (values copied verbatim from `inner_loop.py`, `test_generator/tools.py` and `architect/tools.py`; `security_catalog="owasp-mobile-2024"`; `prompt_vars={}` for now, filled in A5/A6; `demo` = today's demo outputs: project `DemoApp`, platform `react-native`, summary `A demo mobile app scaffolded by the mock pipeline.`, files `{"src/App.tsx": "// demo generated component\n"}`, test_files `{"src/App.test.tsx": "// demo test\n"}`), `registry.py`. Update `state.py` imports.
- [ ] **Step 4:** `pytest -q` → all pass (1 xfail). `mypy src/ --strict` clean.
- [ ] **Step 5: Commit** `feat(profiles): TargetProfile types, registry and mobile profile`

### Task A2: Web, desktop and CLI profiles + `Dockerfile.python`

**Files:**
- Create: `src/profiles/web.py`, `src/profiles/desktop.py`, `src/profiles/cli.py`, `docker/Dockerfile.python`
- Modify: `src/profiles/registry.py`
- Test: `tests/test_profiles.py`

**Interfaces:**
- Consumes: A1 types.
- Produces: three registered profiles with these toolchains:
  - `JS_TOOLCHAIN` (shared by web `react-vite` and desktop `electron`): image `mobile-agent-node`, `docker/Dockerfile.node`, install `npm install`, lint `npm run lint --if-present`, test `npm test --if-present`, coverage `npx vitest run --coverage --coverage.reporter=text || true`, format `default`, `source_exts` `(".ts", ".tsx", ".js", ".jsx")`, `test_markers` same as mobile.
  - `PY_TOOLCHAIN` (cli `python-typer`): image `mobile-agent-python`, `docker/Dockerfile.python`, install `pip install -q -e ".[dev]"`, lint `ruff check .`, test `pytest -q`, coverage `pytest -q --cov=. --cov-report=term || true`, format `pytest-cov`, `source_exts` `(".py",)`, `test_markers` `("tests/", "_test.py", "conftest.py")`, `test_basename_prefixes` `("test_",)`.
  - `test_kinds` `("unit", "integration")` for all three. Each has one platform, so `layout_priority = (that platform,)` and `layout_aliases` = (`"react"`/`"vite"`), (`"electron"`), (`"typer"`). `security_catalog`: web/desktop `owasp-top10-2021`, cli `cwe-top25`. `demo` fixtures: web `src/App.tsx` + `src/App.test.tsx`; desktop `src/main.ts` + `src/main.test.ts`; cli `src/app/cli.py` + `tests/test_cli.py`. Layout contents are the builder's choice.
- `docker/Dockerfile.python`: `python:3.12-slim`, `WORKDIR /app`, preinstalls `ruff pytest pytest-cov`, `CMD ["sleep", "infinity"]`. Header comment in the style of `Dockerfile.node`.

- [ ] **Step 1: Write failing tests:** `test_list_profiles_order` (`("mobile","web","desktop","cli")`). `test_every_profile_is_well_formed`, parametrized over profiles: ≥1 platform, `default_platform ∈ platform_ids()`, every `layout_priority` entry ∈ ids, `demo.platform ∈ ids`, every toolchain's `dockerfile` exists on disk. `test_profile_for_platform` (`"electron"` → desktop, `"flutter"` → mobile). `test_cli_toolchain_values` (exact values above). Remove the A1 `xfail` marker.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement the three profiles + Dockerfile and register them.
- [ ] **Step 4:** `pytest -q` → pass; mypy clean.
- [ ] **Step 5: Commit** `feat(profiles): web, desktop and cli profiles + python toolchain image`

### Task A3: State, API, CLI and DB carry the profile

**Files:**
- Modify: `src/orchestrator/state.py` (`AgentState.profile`, `UserRequest.profile` + validator, `create_initial_state`), `src/api/run_manager.py` (`RunRecord.profile`, `RunManager.create(..., profile: str = "mobile")`, `summary()`), `src/api/main.py` (`GET /api/profiles`, start passes profile, snapshot includes profile), `src/__main__.py` (`--profile`), `src/db/models.py` (`Project.profile`)
- Create: `alembic/versions/002_project_profile.py`
- Test: `tests/test_api.py`, `tests/test_cli.py`, `tests/test_orchestrator.py` (or wherever `create_initial_state` is tested)

**Interfaces:**
- `UserRequest.profile: ProfileId = "mobile"`. A `model_validator(mode="after")` raises `ValueError` when `platform` is not `None` and not in `get_profile(profile).platform_ids()`. The message names both values.
- `AgentState.profile: ProfileId`; `create_initial_state` sets `profile=request.profile`.
- `GET /api/profiles` → `{"profiles": [{"id", "display_name", "description", "default_platform", "platforms": [{"id", "label"}]}]}` in registry order.
- Run summary and snapshot include `"profile"`.
- CLI: `run(prompt: str, platform: Optional[Platform] = None, profile: ProfileId = "mobile") -> AgentResponse`. `--profile` choices = `get_args(ProfileId)`, default `mobile`. On a mismatch, `parser.error(...)` (exit 2).
- Migration `002`: `down_revision = <001's revision id>`, adds nullable `projects.profile String(16)`; downgrade drops it.

- [ ] **Step 1: Write failing tests:**
  - `test_user_request_defaults_profile_to_mobile`
  - `test_user_request_rejects_platform_outside_profile` (`profile="web", platform="flutter"` → `ValidationError`)
  - `test_initial_state_carries_profile`
  - `test_get_profiles_lists_four_in_order` (ids + mobile's 4 platform ids/labels)
  - `test_start_rejects_mismatched_profile_platform` (POST → 422)
  - `test_start_without_profile_is_mobile` (summary profile == "mobile")
  - `test_cli_rejects_mismatched_profile_platform` (exit code 2)
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement. The registry import in `state.py` is safe because `src/profiles` never imports `orchestrator`.
- [ ] **Step 4:** `pytest -q` → pass. `alembic upgrade head && alembic downgrade -1 && alembic upgrade head` against local Postgres (`docker-compose up -d`) succeeds. If Docker is down, note it in the task report; CI runs `alembic upgrade head`.
- [ ] **Step 5: Commit** `feat(api): carry target profile through state, API, CLI and DB`

### Task A4: Inner loop and test generation use the profile toolchain

**Files:**
- Modify: `src/agents/coder/inner_loop.py` (delete `_Profile`, `_NODE_PROFILE`, `_FLUTTER_PROFILE`, `_PROFILES`, `_profile_for`), `src/orchestrator/nodes.py:102-133` (pass the profile), `src/agents/test_generator/tools.py` (delete `_CoverageProfile` tables, `_SOURCE_EXTS`, `_TEST_MARKERS`), `src/agents/test_generator/agent.py` (delete `_kinds_for`), `tests/conftest.py` (fake runner signature)
- Test: `tests/test_inner_loop.py`, `tests/test_test_generator.py` (use existing file names)

**Interfaces:**
- `InnerLoopRunner.run(self, files: dict[str, str], platform: Optional[str], profile: Optional[str] = None) -> InnerLoopResult`. The toolchain is `get_profile(profile).spec_for(platform).toolchain`. `nodes.inner_loop_check` passes `state.get("profile")`.
- `analyze_code_structure_tool(files: dict[str, str], toolchain: Toolchain) -> CodeStructure`. A path is a test if any `test_markers` substring occurs in the `\`→`/` normalized path (today's rule, unchanged) **or** its basename starts with any `test_basename_prefixes`.
- `parse_coverage_percent(output: str, fmt: CoverageFormat = "default") -> float`. `"default"` is today's algorithm, unchanged. `"pytest-cov"` takes the last `NN%` on the first line starting with `TOTAL`, else `0.0`.
- `run_coverage_tool(runner: DockerRunner, files: dict[str, str], toolchain: Toolchain) -> CoverageResult`.
- `TestGeneratorAgent.run` resolves the spec from `state["profile"]` + `state["platform"]` and requests `list(spec.test_kinds)`.

- [ ] **Step 1: Write failing tests:**
  - `test_inner_loop_uses_python_toolchain_for_cli` (fake DockerRunner records `ensure_image("mobile-agent-python", "docker/Dockerfile.python")` and the `ruff check .` / `pytest -q` commands)
  - `test_inner_loop_mobile_unknown_platform_falls_back_to_node` (parity)
  - `test_python_test_file_classification` (Review Focus 3)
  - `test_parse_pytest_cov_total` (output with `src/a.py ... 40%` then `TOTAL ... 83%` → `83.0`; no TOTAL → `0.0`)
  - `test_default_coverage_parse_unchanged` (existing Jest/Flutter samples)
  - `test_test_kinds_from_profile` (flutter → includes `widget`; electron → not)
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement; update callers and conftest stubs mechanically.
- [ ] **Step 4:** `pytest -q` → pass (all pre-existing inner-loop/test-gen tests green); mypy clean.
- [ ] **Step 5: Commit** `refactor(agents): resolve inner-loop and coverage toolchains from the profile`

### Task A5: Prompt templating + Architect via profile

**Files:**
- Create: `src/profiles/prompts.py`, `tests/fixtures/prompts/mobile/{architect,coder,reviewer,test_generator}_system.md` (copies of today's files, made **before** editing them)
- Modify: `config/prompts/{architect,coder,reviewer,test_generator}_system.md` (mobile passages → `{{placeholders}}`), `src/profiles/{mobile,web,desktop,cli}.py` (`prompt_vars`), `src/agents/architect/{tools,agent,schemas}.py`, the four agents' `_load_system_prompt`
- Test: `tests/test_prompts.py`, `tests/test_architect.py`

**Interfaces:**
- `render_prompt(name: str, profile: TargetProfile, extra: Optional[Mapping[str, str]] = None) -> str`. Loads `config/prompts/{name}_system.md` and replaces every `{{key}}` from `profile.prompt_vars` merged with `extra`. Raises `KeyError(key)` for an unresolved placeholder. Cached on `(name, profile.id)` when `extra` is None.
- Each agent: an explicit `system_prompt=` constructor argument still wins for every profile. Otherwise the agent renders the prompt for the run's profile inside `run()`.
- `analyze_requirements(prompt: str, profile: TargetProfile) -> dict[str, object]` returns `suggested_platform` (the unique max-hit platform with >0 hits, else `None`) plus `f"{platform.replace('-', '_')}_signals"` lists for platforms that have signals. Mobile output is equal to today's dict.
- `default_folder_structure(tech_stack: TechStack, profile: TargetProfile) -> FolderStructure`. For `p` in `profile.layout_priority`: if any alias of `p` is in `framework.lower()` or `tech_stack.platform == p` → `p`'s layout. Otherwise `generic_layout`. This reproduces today's flutter-before-RN precedence exactly.
- `ArchitectAgent.run`: hint = explicit platform, else heuristic suggestion, else `default_platform` when the profile has exactly one platform. If `doc.tech_stack.platform ∉ profile.platform_ids()`, it is replaced with `default_platform`, a warning is logged, and the returned `platform` / `architecture_spec` carry the coerced value.
- `TechStack.platform` description: `"Target platform (must be one of the selected profile's platforms)."`

- [ ] **Step 1:** Copy the four current prompt files into `tests/fixtures/prompts/mobile/`.
- [ ] **Step 2: Write failing tests:**
  - `test_mobile_prompts_render_identically`: `render_prompt(n, get_profile("mobile")) == fixture text` for all 4.
  - `test_every_prompt_renders_for_every_profile`: no `{{` left, no `KeyError`.
  - `test_non_mobile_prompts_do_not_say_mobile`: rendered web/desktop/cli prompts contain no `"mobile"` (case-insensitive).
  - `test_analyze_requirements_mobile_parity`: two prompts, exact dicts.
  - `test_default_folder_structure_precedence`: framework `"React Native"` + platform `"flutter"` → Flutter layout.
  - `test_architect_coerces_foreign_platform` (Review Focus 2): mock client returns `platform="flutter"` under the web profile → state `platform == "react-vite"`.
- [ ] **Step 3:** run → FAIL.
- [ ] **Step 4:** Implement. Placeholder names and the non-mobile wording are the builder's choice. Mobile's `prompt_vars` must hold the removed text verbatim.
- [ ] **Step 5:** `pytest -q` → pass; mypy clean; `grep -rniE "react.native|flutter|mobile" src --include=*.py | grep -v "src/profiles/"` shows only docstrings/comments and the whitelisted literals listed in spec §8.
- [ ] **Step 6: Commit** `feat(profiles): profile-templated prompts and profile-aware Architect`

### Task A6: Security catalogs, schema rename, Python dependency audit

**Files:**
- Create: `src/agents/security/catalogs.py`, `tests/fixtures/prompts/mobile/security_system.md`
- Modify: `src/agents/security/{schemas,agent,tools}.py`, `config/prompts/security_system.md`, `src/profiles/*.py` (no new vars needed if the catalog block comes from `extra`), `tests/test_security.py` (mechanical rename)
- Test: `tests/test_security.py`, `tests/test_prompts.py`

**Interfaces:**
- `catalogs.py`: `CATALOGS: dict[CatalogId, Catalog]`, where `@dataclass(frozen=True) Catalog(id: CatalogId, name: str, categories: Mapping[str, str])`. `owasp-mobile-2024` = `OWASP_MOBILE_TOP_10` from `owasp_rules.py` (reused, not copied). `owasp-top10-2021` = A01–A10 with official titles. `cwe-top25` = ≥8 CWE ids (`"CWE-78"` style) relevant to CLIs (subset is the builder's choice). Also `render_catalog_block(catalog: Catalog) -> str`, which must reproduce today's mobile category section verbatim for `owasp-mobile-2024`.
- `SecurityFinding.category_id: str` (replaces `owasp_id`) + `catalog: Optional[CatalogId] = None`.
- `scan_model_for(catalog: CatalogId) -> type[SecurityScan]`: a runtime `create_model` whose findings' `category_id` is a `Literal` of that catalog's ids, cached per catalog.
- `SecurityAgent.run` reads `state["profile"]`, renders the prompt with `extra={"security_catalog_name": ..., "security_catalog_block": ...}`, validates with `scan_model_for(...)` and sets `catalog` on every finding in the report. Score/critical are unchanged.
- `check_dependencies_tool` also audits root `requirements*.txt` (flag each requirement line lacking `==`; ignore blanks, `#` comments, `-r`/`-c`/`--` options; strip `; markers`) and `pyproject.toml` `[project].dependencies` + `[project.optional-dependencies]` via `tomllib` (same rule; invalid TOML → one note).

- [ ] **Step 1:** Copy `config/prompts/security_system.md` to the fixture.
- [ ] **Step 2: Write failing tests:**
  - `test_mobile_security_prompt_renders_identically`
  - `test_scan_model_rejects_foreign_category` (`"A01"` invalid for mobile; `"M42"` invalid; `"CWE-78"` valid for cli)
  - `test_report_sets_catalog_and_same_score` (mobile findings → same score as before + `catalog == "owasp-mobile-2024"`)
  - `test_requirements_audit` (Review Focus 5: `requests==2.31.0`, `# c`, `-r base.txt`, `pkg>=1; python_version<"3.13"` → exactly one note, for `pkg`)
  - `test_pyproject_audit` (unpinned dep flagged; invalid TOML → one note)
- [ ] **Step 3:** run → FAIL.
- [ ] **Step 4:** Implement; rename `owasp_id` in existing tests.
- [ ] **Step 5:** `pytest -q`, mypy, ruff → green.
- [ ] **Step 6: Commit** `feat(security): per-profile catalogs, category_id findings, python dependency audit`

### Task A7: Demo graph per profile + end-to-end API demo for all profiles

**Files:**
- Modify: `src/orchestrator/demo.py` (`build_demo_graph(delay: float = 0.5, profile: str = "mobile")`), `src/api/main.py` (pass the request profile), `CHANGELOG.md`
- Test: `tests/test_demo.py` (existing demo test file), `tests/test_api.py`

**Interfaces:**
- The demo stubs read `get_profile(profile).demo`. The architect stub emits `project_name`, `tech_stack.platform`, `summary` and `platform`. The coder emits `demo.files`, the test generator `demo.test_files`, and the security stub's message names the catalog (`CATALOGS[...].name`). Topology and gates are unchanged.

- [ ] **Step 1: Write failing tests:**
  - `test_demo_graph_uses_profile_fixture`, parametrized over 4 profiles (final state `platform == demo.platform`, `source_code` ⊇ `demo.files`)
  - `test_ws_demo_run_completes_for_each_profile`: parametrized version of the existing WS test with `json={"prompt": "x", "profile": p}`; asserts 2 approvals (each approve → 200), `completed`, and that the summary profile == p
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full gate: `pytest -q`, `mypy src/ --strict`, `ruff check .`, `ruff format --check` on changed files → green. Run the API/streaming tests 5× in a row → all pass.
- [ ] **Step 5:** CHANGELOG `[Unreleased]` → `#### Added (Sprint 9 — PR-A — TargetProfile core)`. Note the `owasp_id`→`category_id` rename under `#### Changed`.
- [ ] **Step 6: Commit** `feat(demo): per-profile demo runs; CHANGELOG for S9 PR-A`
- [ ] **Step 7: STOP — user gate.** Ask the user to approve push + PR to `develop`. Do not push before a yes.

---

## PR-B — Dashboard: React 19 + EVA-UI migration and profile picker (`feature/s9b-profiles-dashboard`, after PR-A merges)

> **Decision 2026-12-20 (user, firm):** the dashboard UI kit is **EVA-UI** (https://www.ff.bio/ui/evangelion, MIT). EVA-UI is React 19 only (shadcn registry, plain CSS), so the dashboard moves from Vue 3 + Pinia to **React 19 + Vite + TS**. The default theme is **`modern`** (Geist + Geist Mono, near-black zinc, square cards; changed from `original` by the user on 2026-12-20). Load Geist fonts manually. Modern's WebGPU grain/bloom layer is out of scope, so the theme runs without post-processing. This supersedes the S8 Vue/SQLGen choice. Task B0 must land before B1. B0 can also start before PR-A merges, because it does not depend on profiles.

### Task B0: Migrate the dashboard to React 19 + EVA-UI (behavior parity)

**Files:**
- Replace: `frontend/` Vue toolchain (`@vitejs/plugin-vue`, `vue`, `pinia`, `vue-tsc`, `@vue/tsconfig`) with `react@19`, `react-dom@19`, `@vitejs/plugin-react`, `zustand`, `@types/react*`. The `build` script becomes `tsc -b && vite build`.
- Add `components.json` with the `@eva` registry (`https://www.ff.bio/r/eva-{name}.json`). Install the **full kit** with `npx shadcn@latest add https://www.ff.bio/r/eva-all.json` into `frontend/src/components/evangelion/`. All 42 components + the Sync Block are listed at https://www.ff.bio/ui/evangelion/components. Load the fonts manually, because Vite has no `next/font`.
- **Component mapping (use EVA components, no hand-rolled widgets):**

  | Dashboard area | EVA-UI components |
  |---|---|
  | Layout / navigation | `EvaShell`, Tabs, Card, Status Plate |
  | ProjectForm (+ B1 profile picker) | Input & Textarea, Segmented Control (profile), Select (platform), Switch (demo mode), Button |
  | ProjectList | Table, Badge (profile/status), Status Plate |
  | AgentGraph (hero) | Logic Flow + Connectors (agent pipeline); System Map as an alternative; keep d3 only where EVA lacks a fit |
  | HITLPanel | Emergency / Emergency Hex (pending gate), Alert Dialog (approve/reject confirm), Alert Flash (new gate), Button |
  | TerminalLogs | Card + Table/mono readout; Toast for run events |
  | MetricCards | Stat Tile, Meter, Level Bars, Progress (inner-loop iterations, coverage, security score, cost), Countdown (cost/iteration limit) |
  | Live telemetry (optional) | Line/Area/Bar Chart, Waveform, Sync Block |
  | Hints | Tooltip, Popover |
- Port: `App.vue` → `App.tsx` wrapped in `<EvaShell theme="modern">`. Port `ProjectForm`, `ProjectList`, `AgentGraph` (EVA Logic Flow + Connectors per the mapping; d3/SVG only as a fallback, styled with `--eu-*` tokens), `HITLPanel` (EVA Alert/Emergency + Button), `TerminalLogs`, `MetricCards` (EVA Stat Tile / Meter) to `.tsx`. `stores/projects.ts` moves from Pinia to Zustand. `composables/useWebSocket.ts` → `hooks/useRunStream.ts`. `types.ts` and `services/api.ts` stay as they are.
- Drop Tailwind if EVA-UI CSS covers the layout. Otherwise keep it only for layout utilities.
- Skip the WebGPU post-processing (`eva-post`), since it targets Next.js. This is explicitly out of scope.
- Update `.github/workflows/*.yml` comment (`vue-tsc` → `tsc`) and `CHANGELOG.md`.

- [ ] **Step 1:** Scaffold React and install EVA-UI. `npm run build` passes on an empty `<EvaShell>`.
- [ ] **Step 2:** Port components and the store one by one. Same API calls and WS events, no backend change.
- [ ] **Step 3:** `npm run build` (strict `tsc -b` + `vite build`) succeeds.
- [ ] **Step 4:** Browser check against `uvicorn src.api.main:app`: a demo run streams, the graph animates, both HITL gates approve and the run reaches `completed`, with no console errors.
- [ ] **Step 5:** CHANGELOG `#### Changed (Sprint 9 — PR-B — dashboard migrated to React 19 + EVA-UI)`. Commit `refactor(frontend): migrate dashboard to React 19 + EVA-UI`.

### Task B1: Profile-first form, profile badge, browser check

**Files:**
- Modify: `frontend/src/types.ts` (`Profile`, `PlatformOption`, `RunSummary.profile`), `frontend/src/services/api.ts` (`listProfiles()`, `startProject(prompt, profile, platform, mode)`), `frontend/src/stores/projects.ts` (`profiles` state, `loadProfiles()`, `start(prompt, profile, platform, mode)`), `frontend/src/components/ProjectForm.tsx` (EVA Segmented Control + Select), `frontend/src/components/ProjectList.tsx` (EVA Badge), `CHANGELOG.md`

**Interfaces:**
- `interface PlatformOption { id: string; label: string }`, `interface Profile { id: string; display_name: string; description: string; default_platform: string; platforms: PlatformOption[] }`.
- Form order: profile segmented control (4 options from `GET /api/profiles`, no hard-coded list), then a platform select filtered to that profile with the first option `Let Architect choose` (value `null`, default; resets when the profile changes), then prompt, demo toggle, Build. The POST body is `{prompt, profile, platform}`.
- `ProjectList` shows a profile badge per run. Styling uses EVA-UI components and `--eu-*` tokens only, with no ad-hoc styles.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** `cd frontend && npm run build` → `tsc -b` + `vite build` succeed.
- [ ] **Step 3:** Browser check: backend `uvicorn src.api.main:app` + `npm run dev`. For each of the 4 profiles, start a demo run, approve both gates and confirm `completed`. Confirm the platform select changes per profile and there are no console errors. Record the results in the PR body.
- [ ] **Step 4:** CHANGELOG `#### Added (Sprint 9 — PR-B — dashboard profile picker)`.
- [ ] **Step 5: Commit** `feat(frontend): profile-first project form and profile badges`
- [ ] **Step 6: STOP — user gate** for push + PR. Stage 1 success = this PR merged.

---

## PR-B2 — Dashboard overview landing + trace tab (`feature/s9b2-overview-trace`, after PR-B merges)

> **SUPERSEDED 2026-12-22:** not built. The user's real goal is cross-service agent orchestration. The overview and trace ideas move into `docs/superpowers/specs/2026-12-22-cross-service-orchestration-design.md` §7. Tasks B2–B4 below are kept for history only.

> **Decision 2026-12-22 (user):** opening straight onto the prompt form "feels odd". The landing becomes an **overview**: summary tiles and recent runs. The prompt form moves behind a **+ NEW BUILD** button that opens a dialog. The user also noted that **no screen offers observability**, so each run gets a **03 TRACE** tab with a timestamped event timeline, per-node durations and costs, and a raw-event inspector. PR-C (real runs) is blocked on a valid API key, so PR-B2 runs first. All UI uses EVA-UI components and `--eu-*` tokens only.

### Task B2: Backend — timestamped events and richer run summaries

**Files:**
- Modify: `src/api/run_manager.py`, `tests/test_api*.py` (or the existing run-manager test module), `CHANGELOG.md`

**Interfaces:**
- `RunManager.append` stamps every event before storing it. The stamp adds `seq` (int, 0-based position in `record.events`) and `ts` (ISO-8601 UTC with milliseconds and a `Z` suffix, e.g. `2026-12-22T10:15:30.123Z`). Keys the event already has are kept.
- `RunRecord` gains three fields:
  - `created_at`: same format as `ts`, set in `__init__`.
  - `ended_at: str | None`: set to the current timestamp by `mark_closed`.
  - `total_cost_usd: float`: starts at 0.0. `append` adds `event["state_delta"]["total_cost_usd"]` for every `node` event that carries one. The delta is the node's increment, because the state reducer is `operator.add`.
- `summary()` adds `created_at`, `ended_at` and `total_cost_usd` (rounded to 6 decimals).
- WS replay sends the stored (stamped) events unchanged. No new endpoint.

- [ ] **Step 1:** TDD tests:
  - Events get consecutive `seq` starting at 0 and a parseable `ts` in the format above.
  - Cost accumulates over node events, and events without cost are ignored.
  - `ended_at` is `None` until `mark_closed`, then set.
  - `summary()` contains the three new keys.
  - Existing API/WS tests still pass. Only mechanical updates are allowed where they compare exact event dicts.
- [ ] **Step 2:** Implement. Full gate green.
- [ ] **Step 3:** CHANGELOG `#### Added (Sprint 9 — PR-B2 — run observability data)`. Commit `feat(api): timestamp run events and expose cost/timing in run summaries`.

### Task B3: Frontend — overview landing and NEW BUILD dialog

**Files:**
- Modify: `frontend/src/App.tsx`, `frontend/src/types.ts` (`RunSummary` + `created_at`, `ended_at`, `total_cost_usd`), `frontend/src/stores/projects.ts` (`clearActive()`), `frontend/src/components/dashboard/ProjectForm.tsx`, `frontend/src/index.css`
- Create: `frontend/src/components/dashboard/Overview.tsx`, `frontend/src/components/dashboard/NewBuildDialog.tsx`

**Behavior:**
- **Sidebar:** title, an `◇ OVERVIEW` nav button (calls `clearActive()`, highlighted when `activeId === null`), the runs list. The form is no longer in the sidebar.
- **Header row** of the main area, always visible: a **+ NEW BUILD** button that opens an EVA/`@ui-sdk/react` Dialog containing `ProjectForm`. A successful submit closes the dialog, and the new run becomes active (existing `start()` behavior). A failed submit keeps the dialog open and shows the error.
- **Overview** shows when no run is selected:
  - Four tiles: TOTAL RUNS; SUCCESS RATE, computed as completed ÷ terminal runs (completed + failed + rejected), shown as `—` when there are none; TOTAL COST in `$` with 4 decimals; AWAITING APPROVAL, the count of `awaiting_hitl`.
  - Runs by profile, as an EVA bar chart (or Level Bars).
  - A recent-runs table, newest first by `created_at`, with columns profile badge, prompt (ellipsis), status plate, cost, started (local time). Clicking a row selects the run.
- Empty state, when there are no runs: tiles show 0 or `—`, the table area reads "No runs yet — start one with + NEW BUILD".
- The overview refreshes its run list on mount and every 5 s while visible (`refreshList`).

- [ ] **Step 1:** Implement. `npm run build` green.
- [ ] **Step 2:** Controller browser check:
  - Overview with 0 runs, then with several runs (demo).
  - The dialog opens, submits and closes, and the run streams.
  - OVERVIEW returns to the landing.
  - No console errors.
- [ ] **Step 3:** CHANGELOG `#### Changed (Sprint 9 — PR-B2 — overview landing)`. Commit `feat(frontend): overview landing and NEW BUILD dialog`.

### Task B4: Frontend — run TRACE tab (observability)

**Files:**
- Modify: `frontend/src/types.ts` (every `StreamEvent` may carry `seq?: number; ts?: string`), `frontend/src/stores/projects.ts` (keep the active run's raw `events: StreamEvent[]`, reset in `resetRunView`), `frontend/src/App.tsx` (third tab `03 TRACE`), `frontend/src/index.css`
- Create: `frontend/src/components/dashboard/TraceView.tsx`, `frontend/src/lib/trace.ts` (pure derivation functions)

**Behavior:**
- **Summary strip:**
  - started (local time), elapsed (`ended − started`, or live `now − started` while running);
  - total cost;
  - node steps;
  - inner and outer loop counts (latest values seen in deltas);
  - HITL wait, the sum of `hitl_resolved.ts − hitl_request.ts` per gate.
- **Timeline table** with one row per event: `#seq`, time offset from the first event (`+12.3s`), type, node or gate, Δt since the previous event, cost Δ (node events), and key fields. Key fields are status, lint/test verdict, security score, iteration counts, decision and error.
  - Rows of type `log` are hidden by default, behind filter chips ALL / NODES / HITL / LOGS / ERRORS. NODES is the default.
  - Clicking a row expands its raw JSON (`<pre>`, mono).
  - A node's duration is approximated as Δt since the previous event, because the graph emits node events on completion. Show this as a tooltip on the Δt header.
- **Cost by node:** an EVA bar chart that sums cost Δ per node name. Hidden when the total cost is 0 (demo).
- Events without `ts` (from an older backend) render with `—` for time fields and do not crash.
- `lib/trace.ts` holds the pure derivations: `buildTimeline`, `summarize`, `costByNode`. The repo has no frontend test runner, so they are kept pure and typed. Adding Vitest is out of scope and recorded as deferred.

- [ ] **Step 1:** Implement. `npm run build` green.
- [ ] **Step 2:** Controller browser check:
  - In a demo run, the TRACE tab shows a timeline with increasing `seq`, sensible offsets and Δt, and both HITL gates with wait times.
  - The filter chips work, row expand shows JSON, and re-selecting a completed run replays an identical trace.
  - No console errors.
- [ ] **Step 3:** CHANGELOG `#### Added (Sprint 9 — PR-B2 — run trace tab)`. Commit `feat(frontend): run trace tab with event timeline`.
- [ ] **Step 4:** Push + PR to develop (user allowed push/PR without asking, 2026-12-21). Merge = **user gate**.

---

## PR-C — Real-run validation (`feature/s9c-real-runs`, after PR-B2 merges)

### Task C1: One real run per profile

**Pass bar (user, 2026-10-19), per profile:** the pipeline runs to the end. The inner loop gets lint + test green within 3 iterations. Coverage ≥ 70%. Manual approval of the security gate at HITL is allowed.

- [ ] **Step 1: STOP — user gate.** Ask the user for ≥1 valid API key in `.env` and for Docker Desktop to be running. Wait for confirmation.
- [ ] **Step 2:** `LANGSMITH_TRACING=false python -m src --profile <p> --prompt "<prompt>"` for each profile. Use RN for mobile and one realistic small prompt per profile (e.g. web "a todo list with local storage", desktop "a markdown note editor", cli "a tool that counts words in files"). Capture the status, inner-loop iterations, lint/test verdicts, coverage, security score and cost.
- [ ] **Step 3:** For each failure, use superpowers:systematic-debugging. Every fix is TDD'd (failing test first) and committed separately (`fix(profiles): ...`).
- [ ] **Step 4:** Write the results table to `docs/superpowers/reports/2026-10-s9-real-runs.md` (profile, prompt, pass/fail per criterion, cost) and summarize it in CHANGELOG.
- [ ] **Step 5:** Full gate green.
- [ ] **Step 6: STOP — user gate** for push + PR. Stage 2 success = all four rows pass.
