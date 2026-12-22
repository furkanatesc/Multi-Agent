# Sprint 9 — TargetProfile (Beyond Mobile) Design Spec

**Date:** 2026-10-19
**Status:** Approved by user 2026-10-19; plan approved 2026-12-20 (dashboard amendment included) — implementation next
**Milestone:** Expansion Milestone A from `docs/05_expansion_vision.md` (greenfield generalization)
**Depends on:** M3 (`v0.6-beta`) — Sprint 8 dashboard + demo mode merged.

---

## 1. Intent

The system is named and built as a *mobile* app generator, but its engine
(LiteLLM router + fallback, LangGraph pipeline, inner/outer loops, HITL,
guardrails, streaming dashboard) is domain-agnostic. The mobile assumptions live
in a thin layer scattered across ~7 places. This sprint turns that layer into a
pluggable **`TargetProfile`** so the same pipeline produces **mobile, web,
desktop and CLI** projects, with mobile being one profile among four.

The user wants **all four** targets. Success is judged in two stages, in order:

1. **Demo:** from the dashboard, pick each profile and watch a keyless
   `mode=demo` run go end-to-end (both HITL gates) with profile-appropriate
   output (layout, files, security catalog).
2. **Real:** with a valid API key, each profile produces a project that is
   actually linted + tested in its Docker image by the inner loop.

## 2. Goals / non-goals / anti-goals

**Goals**
- One `TargetProfile` interface; every mobile-specific lookup goes through it.
- Four first-class profiles: `mobile`, `web`, `desktop`, `cli`.
- Dashboard: user **picks the profile first**, then (optionally) a platform
  within it, then writes the prompt.
- Demo mode works for every profile; real mode works for every profile.

**Non-goals (explicitly deferred — not silently dropped)**
- Security/CTF/"exploit" profile — per vision doc it must be a separately,
  deliberately scoped profile; out of this sprint.
- Brownfield mode / gortex fork (Expansion Milestone B).
- Renaming the repo/package ("Mobile" in names stays).
- Architect *inferring* the profile from the prompt (user picks it).
- Multiple stacks per new profile (e.g. web Vue/Svelte, desktop Tauri, CLI Go).
  The interface must allow adding them later; we ship one each.

**Anti-goals (failure even if it "works")**
- Any behavior change for existing mobile runs (same platforms, heuristics,
  layouts, images, commands, OWASP Mobile scoring). Existing tests stay green
  unmodified except for mechanical import/signature updates.
- `if profile == "web"` branches sprinkled through agents/nodes. Profile data
  lives in one place; consumers ask the profile.
- Security gate becoming non-deterministic (scoring stays computed, not LLM-emitted — Decision #6).

## 3. Decisions

| Decision | Choice | Whose call |
|---|---|---|
| Targets | mobile, web, desktop, cli — all in this sprint | user |
| Success order | demo for all profiles first, then real runs with a valid key | user |
| Selection UX | user picks profile first in the dashboard/CLI; platform within profile optional (Architect suggests if omitted, as today) | user (profile first); platform-within-profile = Claude |
| Web stack | React + Vite + TypeScript; ESLint / Vitest; existing `docker/Dockerfile.node` | Claude |
| Desktop stack | Electron + TypeScript; ESLint / Vitest on main+renderer logic (no GUI in container); existing Node image | Claude — Tauri rejected: needs a Rust toolchain in Docker |
| CLI stack | Python + Typer; Ruff / pytest + coverage; **new** `docker/Dockerfile.python` | Claude — matches project language, fastest tests |
| Security catalogs | mobile → OWASP Mobile Top 10 (2024, unchanged); web + desktop → OWASP Top 10 (2021); cli → curated CWE Top 25 subset. Same severity weights / `compute_score` / `has_critical` for all | Claude |
| Default profile | `mobile` when omitted (backward compatible API/CLI) | Claude |

## 4. Current mobile coupling (to be routed through the profile)

| Location | Today |
|---|---|
| `src/orchestrator/state.py` | `Platform = Literal["react-native","flutter","native-ios","native-android"]`; `UserRequest.platform`, `ProjectState.platform` |
| `src/agents/architect/tools.py` | Flutter/RN keyword signals; `_RN_LAYOUT` / `_FLUTTER_LAYOUT` / `_GENERIC_LAYOUT` |
| `src/agents/architect/schemas.py` | `TechStack.platform: Platform` ("Target mobile platform.") |
| `src/agents/coder/inner_loop.py` | private `_Profile` table (image, dockerfile, install/lint/test) keyed by platform, Node default |
| `src/agents/test_generator/{agent,tools}.py` | private `_CoverageProfile` table; Flutter adds widget tests |
| `src/agents/security/owasp_rules.py` + prompt | OWASP Mobile Top 10 `OWASPCategory` literal |
| `config/prompts/*.md` | mobile wording in architect/coder/test_generator/security prompts |
| `src/orchestrator/demo.py` | hard-coded `react-native` stub outputs |
| `src/__main__.py`, `frontend/` ProjectForm/api/store | platform choices hard-coded |
| `src/db/models.py` | `platform String(32)` — no change needed; add nullable `profile` column (migration) |

## 5. Design

### 5.1 `TargetProfile` (new package `src/profiles/`)

A frozen dataclass (or Pydantic model) + a registry. Each profile defines:

- `id`: `"mobile" | "web" | "desktop" | "cli"` (`ProfileId` literal).
- `display_name`, `description` (for UI).
- `platforms`: ordered list of platform ids it supports, plus a `default_platform`.
  - mobile: `react-native`, `flutter`, `native-ios`, `native-android`. `default_platform = "react-native"` — only used as the toolchain fallback (exactly today's Node fallback); the user/Architect still choose freely, nothing is forced. *(Claude's call)*
  - `native-ios` / `native-android` have **no dedicated toolchain today** (they silently fall back to Node). Parity wins: they are registered with an explicit `toolchain = <the RN/Node toolchain>` and a comment marking them "no native toolchain yet". Real Swift/Kotlin images are a non-goal. *(Claude's call)*
  - web: `react-vite`. desktop: `electron`. cli: `python-typer`.
- Per platform, a **toolchain**: `image`, `dockerfile`, `install_cmd`,
  `lint_cmd`, `test_cmd`, `coverage_cmd`, coverage-report parsing hint, and
  `test_kinds` (e.g. Flutter adds `widget`). This *replaces* the private
  `_Profile` / `_CoverageProfile` tables — values for RN/Flutter copied verbatim.
- Architect hints: `platform_signals` (keyword → platform bias; mobile keeps the
  existing Flutter/RN lists) and `layouts` per platform (mobile keeps existing
  layouts verbatim; new ones for web/desktop/cli).
- `security_catalog`: id (`owasp-mobile-2024` | `owasp-top10-2021` | `cwe-top25`)
  + category ids + short descriptions used in the security prompt; scoring weights shared.
- `prompt_context`: a short block injected into architect/coder/test-gen/security
  prompts describing the target ("You are building a web app with React+Vite…").
  Prompts become templates with a `{target_context}` slot; mobile's context
  reproduces today's wording.
- `demo_fixture`: canned ADR/tech-stack/file list used by `demo.py`.

Registry: `get_profile(id)`, `list_profiles()`, `profile_for_platform(platform)`.
Profiles are **Python definitions**, not YAML (typed, mypy-checked) — Claude's call.

### 5.2 State + API

- `Platform` becomes the union of all profiles' platform ids (still a `Literal`,
  generated from/asserted against the registry in a test so they cannot drift).
- `UserRequest` gains `profile: ProfileId = "mobile"`; validator rejects a
  `platform` that does not belong to the chosen profile (422).
- `ProjectState` gains `profile`. Initial state sets it; nodes read it.
- `GET /api/profiles` → profiles with display names, descriptions, platforms
  (drives the dashboard form; no hard-coded list in the frontend).
- `POST /api/projects?mode=` body accepts `profile`; run summaries/snapshots
  include `profile`.
- CLI: `python -m src --profile web [--platform react-vite] --prompt ...`.
- DB: Alembic migration adds nullable `projects.profile String(16)`.

### 5.3 Agents

- **Architect:** heuristics + layouts come from `state.profile`. `TechStack.platform`
  description becomes target-neutral. A platform outside the profile from the
  LLM is coerced to the profile default (logged), never crashes.
- **Coder / InnerLoopRunner:** toolchain resolved via the profile+platform;
  unknown platform → the profile's default platform toolchain (today: Node).
- **TestGenerator:** coverage toolchain + `test_kinds` from the profile.
- **Security:** prompt section from `security_catalog`; `compute_score` /
  `has_critical` unchanged. *(Claude's call)* `SecurityFinding.owasp_id` is
  renamed to **`category_id`** and a **`catalog`** field is added (CWE ids are not
  OWASP ids, so keeping the old name would be misleading). The LLM-facing schema
  is built **per profile at runtime** (`pydantic.create_model` with a `Literal` of
  that catalog's ids) so the model can only emit valid categories; the stored /
  API `SecurityReport` uses `category_id: str` + `catalog`. Mobile parity means
  same category values, severities and scores — the field rename is the one
  accepted shape change (noted in CHANGELOG).
- **Security tooling for Python (in PR-A scope — *Claude's call*):**
  `check_dependencies_tool` also reads `requirements*.txt` / `pyproject.toml`;
  `parse_coverage_percent` gains a pytest-cov parser that reads the `TOTAL` line
  (the profile's toolchain names which parser to use). semgrep keeps its generic
  rule packs; per-catalog packs are deferred.
- **Reviewer / Deployer:** no change expected beyond prompt context.

### 5.4 Docker

- New `docker/Dockerfile.python` (python:3.12-slim + pip; image tag
  `mobile-agent-python` — naming kept consistent; rename is a non-goal).
- Web and desktop reuse `mobile-agent-node`. Electron tests must not need a
  display: generated desktop projects keep testable logic out of Electron
  APIs, and the prompt says so; no Xvfb in the image.

### 5.5 Demo mode

`build_demo_graph(profile=..., delay=...)` uses the profile's `demo_fixture`
so each profile's demo run shows its own ADR, platform, file list and security
catalog. Same topology, same real HITL gates.

### 5.6 Dashboard

- `ProjectForm`: profile picker first (4 cards/segmented control from
  `GET /api/profiles`), then platform select filtered to that profile
  (optional, "let Architect choose" default), then prompt + demo toggle.
- Run list + header show the profile badge. No other UI changes.
- **Amendment 2026-12-22 (user):** the landing becomes an overview (summary
  tiles + recent runs); the form moves into a `+ NEW BUILD` dialog. Each run gets
  a `03 TRACE` tab (timestamped event timeline, per-node Δt and cost, HITL wait,
  raw-event inspector). Backend stamps events with `seq`/`ts` and run summaries
  carry `created_at`/`ended_at`/`total_cost_usd`. Delivered as PR-B2, ahead of
  PR-C. LangSmith deep links and a frontend test runner are out of scope (deferred).

## 6. Delivery (PRs)

1. **PR-A — Profile core (backend, pytest-gated):** `src/profiles/`, state/API/CLI/DB
   changes, agents routed through the profile, prompt templating, security
   catalogs, demo fixtures for all four profiles, `Dockerfile.python`. Mobile
   regression suite stays green.
2. **PR-B — Dashboard profile picker (build/type-check gated)** + browser check
   of a demo run for each profile. → **Stage 1 success.**
2b. **PR-B2 — Overview landing + trace tab** (amendment 2026-12-22, build-gated + browser check).
3. **PR-C — Real-run validation:** with a valid key, one real run per profile
   through the inner loop; fix prompt/toolchain issues found; record results in
   CHANGELOG. **Pass bar per profile (user, 2026-10-19):** the pipeline runs to
   the end; the inner loop gets lint + test green within the existing retry
   budget (3); coverage ≥ 70%. If the security gate stops on a critical finding,
   approving it manually at HITL is allowed (security perfection is not required;
   compiling + passing tests is). **Blocked on the user providing ≥1 valid API key** (current
   `.env` keys are placeholders) — will stop and ask at that point. → **Stage 2 success.**

## 7. Testing

- Registry: every profile has ≥1 platform, every platform has a toolchain and a
  layout (native-ios/android: the explicit RN toolchain + generic layout, as today), `Platform` literal == union of registry platforms, `default_platform ∈ platforms`.
- Mobile parity: RN/Flutter toolchains, layouts, signals, OWASP Mobile output
  identical to pre-sprint values (golden tests).
- Request validation: profile/platform mismatch → 422; profile omitted → mobile.
- Per-profile: architect picks a valid platform; inner loop resolves the right
  image/commands; security prompt uses the right catalog; demo graph completes
  through both gates for each profile (parametrized).
- API: `GET /api/profiles`; start with each profile in demo mode via WS.
- Frontend: `tsc -b` + build; manual browser check per profile (PR-B).
  **Amendment 2026-12-20 (user decision):** the dashboard UI kit is **EVA-UI** (https://www.ff.bio/ui/evangelion, MIT, `modern` theme). Because it is React-only, PR-B first migrates the dashboard from Vue 3 + Pinia to React 19 + Vite + Zustand with behavior parity (plan Task B0). Then the profile picker is built with EVA components (plan Task B1). The EVA WebGPU post-processing is out of scope.
- Real runs (PR-C): manual, documented; not in CI (no keys/Docker in CI).

## 8. Acceptance criteria

- [ ] Four profiles registered; no mobile-specific **heuristic, layout, toolchain or prompt wording** remains outside `src/profiles/` (grep check, excluding tests/docs). *Whitelisted (Claude's call):* the static type literals mypy needs — `Platform` in `state.py`, `TestKind` (`"widget"`), the security catalog id literals — each guarded by a test asserting equality with the registry so they cannot drift.
- [ ] Existing mobile behavior unchanged (parity tests).
- [ ] Dashboard: profile picked first; demo run completes for all four profiles.
- [ ] With a valid key: one real run per profile meets the PR-C pass bar (§6.3: completes, lint+test green within 3 inner iterations, coverage ≥ 70%; manual security-gate approval allowed).
- [ ] Full suite + mypy --strict + ruff green; CI green; CHANGELOG updated per PR.

## 9. Left to the builder

File-level organization inside `src/profiles/`, exact layout contents for
web/desktop/cli, exact CWE subset, prompt wording, dashboard picker styling
(follow existing dashboard tokens).
