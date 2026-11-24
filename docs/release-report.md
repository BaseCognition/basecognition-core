# BaseCognition Core 0.1.0: release-candidate report

Date: 2026-11-24. Branch `claude/dreamy-faraday-ypemb4`. Not tagged, published or deployed.
Everything stated here was run in the development container unless marked otherwise.

## 1. What was built

A single Python package (`src/basecognition`, 89 modules, mypy `--strict` clean). One
`VerificationService` behind CLI, REST, Python SDK, MCP and (via REST) TypeScript. Structure and
decisions: `docs/architecture.md`, ADRs 0001-0007.

**Deviations from the brief, and choices made**

* Expression evaluator: cel-python 0.5.0 behind a restricted dialect (`cel-subset/1`, ADR 0002).
* AI-extracted intent is *assessable but labelled*, and only when an intent authority opts in.
  Tool-call-derived intent is never assessable.
* The compiler's model proposes structured requirements only; expressions are always generated
  deterministically.
* Composite children are pinned (version + digest + mapped intent) at registration.
* Extensions beyond the brief's illustrative format: `event_aliases`, `applies_if_inputs`,
  `observe`/`expect`, `time_filtered` evidence, evidence chaining (`{ref: evidence.x.y}`).
* Real model adapter: OpenAI (per founder decision), opt-in.

## 2. How to run

```bash
uv sync --all-extras
./scripts/gate.sh
uv run basecognition demo refund          # also: support, pr, migration, offboarding, compiler
uv run basecognition serve                # REST on 127.0.0.1:8787
uv run basecognition mcp --role agent     # MCP stdio server
uv run basecognition worker run           # pending evidence polling
cd sdks/typescript && npm ci && npm test
./scripts/release_smoke.sh                # wheel in a fresh venv → demo verdict + /healthz
docker compose up --build                 # not runnable here (no Docker daemon)
```

## 3. Verification coverage

* **Generic connectors (6):** REST/OpenAPI, MCP (stdio), SQL (PostgreSQL), browser
  (Playwright), command/CI (artifacts + bubblewrap), webhooks/events. All implemented and tested
  against local services or fixtures.
* **Application integrations (6):** Stripe, GitHub, PostgreSQL, Zendesk, Shopify, Gmail. All
  **fixture-tested only**; PostgreSQL also tested against a real local PostgreSQL 16 server.
  **Live-tested: none** (no credentials were available, by founder decision).
* **Contracts:** 25 application templates, 160 fixture cases (positive, negative, unavailable,
  stale/wrong identity for every template), 3 composites, 1 example contract.
* **Demos:** refund 8/8, support 8/8 (incl. AI variant), PR 9/9 (incl. 2 sandboxed runs),
  migration 6/6, offboarding 6/6, compiler 5/5.
* **Experimental:** natural-language intent, Verification Compiler, OpenAI adapter (mock
  transport only).

## 4. Evidence of completion (commands actually run)

| Command | Result |
|---|---|
| `./scripts/gate.sh` | ruff OK, ruff format OK, mypy --strict OK (89 files), **pytest 1219 passed** (4 deprecation warnings from dependencies) |
| `uv run python scripts/scorecard.py` | **201 labelled scenarios, 201 match, 0 false passes, 0 false failures** (`docs/scorecard.md`) |
| `uv run python scripts/bench.py` | `docs/benchmarks.md`: ≈0.15-0.19 ms median per CEL check, ≈2.0-2.2 ms per 7-check contract evaluation, ≈145-230 ms per end-to-end fixture refund (two runs; varies with machine load) |
| `./scripts/release_smoke.sh` | wheel installs in a fresh venv; 25+ approved bundled contracts; demo exit code 1 for FAILED; API healthy |
| `npm test` (via `tests/integration/test_typescript_sdk.py`) | live TS → Python runtime test passed (mismatch → FAILED, replay matches) |
| `docker compose config -q` | valid |
| Docker image build / container smoke | **not run** (no Docker daemon in this environment). A CI job is defined but has not been observed running |

## 5. Acceptance gates (§18)

| Gate | Status | Notes |
|---|---|---|
| AC-01 offline install/quickstart | met | `uv sync` + demos; wheel smoke in a fresh venv |
| AC-02 one runtime, no scenario logic in evaluator | met | cross-provider conformance test |
| AC-03 25 templates + composites with fixtures | met | 160 cases; 3 composites |
| AC-04 6 generic + 6 applications, fixture vs live distinguished | met (fixture) | live testing: none |
| AC-05 refund mismatch semantics | met | action VERIFIED, intent FAILED, overall FAILED |
| AC-06 stale/unrelated/wrong-account rejected; state ≠ causation | met | evaluator + contract cases |
| AC-07 pending persists/resumes, deadlines/budgets, no action retry | met | worker + service tests |
| AC-08 receipt content + deterministic replay | met | replay digest-verified, source never contacted |
| AC-09 compiler draft → seeded faults → approval → AI-disabled runtime | met (experimental) | compiler demo + tests |
| AC-10 NL intent labelled, invalid/ambiguous safe, no calls when disabled | met | intent tests |
| AC-11 Python SDK, TS, CLI, REST, MCP on shared runtime | met | live TS, stdio MCP, CLI, REST tests |
| AC-12 security regressions | met | no independent audit |
| AC-13 tests, CI, lockfile, builds, container smoke | **partial** | all local checks pass; container image not built here; CI not observed running |
| AC-14 docs match implementation | met | README, docs/, integrations, ADRs |
| AC-15 this report | met | |

## 6. Security review

Controls are listed in `docs/trust-model.md` with their tests. Unsafe features are disabled by
default:
* AI features
* unauthenticated API (loopback only, never admin)
* private-network destinations
* local command execution without bubblewrap

Residual risks:
* coarse OAuth scopes (Gmail, Zendesk)
* side-effecting DB functions under READ ONLY
* trusted code plugins
* SQLite not encrypted at rest
* best-effort webhooks
* UI evidence may be stale

The protections are covered by the security regression tests listed in the trust model. They
are not an external audit.

## 7. Remaining work and decisions for the founder

1. **Live sandbox testing:** run each integration against its sandbox (Stripe test mode, a
   GitHub repo, Zendesk/Shopify dev stores, a Gmail test mailbox) and re-verify field
   mappings against the pinned API versions (Shopify `2024-10`, GitHub `2022-11-28`).
2. **Docker:** build and run the image (the CI `compose` job), and observe GitHub Actions
   passing on the branch.
3. **OpenAI:** live-test the adapter with your key (`ai.enabled: true`) on the compiler and
   intent demos.
4. **Decisions needed:**
   * the package name on PyPI/npm, and when to publish
   * whether bundled templates should stay `approved` by default
   * the support policy for the `cel-python` dependency
   * whether to add signed receipts next
5. **Possible next milestones:**
   * signed receipts
   * PostgreSQL storage backend
   * OAuth token refresh helpers
   * more webhook source presets
   * Snowflake/Databricks providers
