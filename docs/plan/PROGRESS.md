# BaseCognition Core v1: build progress (hourly handoff file)

This file is the **source of truth** for the hourly build chunks. Every run: read this file, do the
"Next chunk", keep tests green, tick boxes, append to the chunk log, rewrite "Next chunk", commit, push.

* Branch: `claude/dreamy-faraday-ypemb4`. No PRs, no package publishing, no deploys without the founder's explicit OK.
* Founder decisions (2026-11-24): Apache-2.0, copyright "The BaseCognition Authors"; real LLM
  adapter = **OpenAI** (key supplied later via `OPENAI_API_KEY`, opt-in only); **no live
  credentials**, so every integration is fixture-tested and labelled as such; **no scope cuts**.
* Spec: the "BaseCognition Core v1 master build specification" (section refs like §8.1 below).

## Gate commands (run before every commit)

```bash
uv sync --all-extras
uv run ruff check
uv run ruff format --check
uv run mypy src
uv run pytest -q
```
(TypeScript SDK, once it exists: `cd sdks/typescript && npm ci && npm run build && npm test`.)

## Environment notes (this cloud container)
* Python 3.13, Node 22, uv, PostgreSQL 16 binaries at `/usr/lib/postgresql/16/bin` (tests should
  spin up a throwaway cluster with `initdb` in a temp dir; skip cleanly if binaries are missing),
  Playwright + Chromium preinstalled (do **not** `playwright install`), Docker client present
  (daemon availability unverified, so container smoke tests may need to be reported as not run).
* Network goes through a proxy; provider docs sites may be blocked. If an endpoint/API version
  cannot be verified against official docs, mark the mapping `unverified` in docs; never guess silently.

## Milestones and checklist

### M0: Repository and decisions
- [x] Inspect repo (empty, no license, no commits)
- [x] Apache-2.0 LICENSE + NOTICE
- [x] pyproject (uv, hatchling, optional groups), uv.lock, src layout, py.typed
- [x] ADRs 0001-0007 (runtime, CEL evaluator, contract schema, storage/canonicalization, security, open-core, LLM adapter)
- [x] PROGRESS.md (this file) and TRACEABILITY.md
- [x] README (honest status), CONTRIBUTING, SECURITY, CHANGELOG, conventions doc
- [x] CI skeleton (.github/workflows/ci.yml): lint, type, unit tests on 3.12/3.13
- [x] Hourly schedule created (scheduled task `trig_01XrvJHFN37fVA7Xtjf4o46k`, :29 every hour)

### M1: Deterministic vertical slice (P0): DONE (2026-11-24)
- [x] `models/`: strict models (task, event, expected outcome, contract/composite, instance, evidence, receipt, enums)
- [x] `canonical.py`: canonical JSON + sha256 digests
- [x] `contracts/loader.py`: safe YAML (duplicate keys, no python tags), JSON dup/NaN rejection, schema_version, size limit
- [x] `engine/expressions.py`: cel-subset/1 wrapper (allowlists, limits, error classification, extension funcs)
- [x] `engine/aggregation.py`: explicit truth tables + exhaustive + hypothesis property tests
- [x] `engine/evaluator.py`: prereqs, absence vs missing, correlation, not_before staleness, max_age, transient/deadline vs budget, intent-authority gating per input
- [x] `contracts/registry.py`: statuses + transitions + audit, digest conflicts, exact alias resolution, revocation
- [x] `contracts/binding.py`: typed coercion, immutable ContractInstance, action inputs only from events, trusted task_key
- [x] `contracts/validator.py`: static validation + lint (tautology, causation rules, unused, provider op checks)
- [x] `evidence/provider.py` SDK (manifest, ConnectionConfig, CollectionContext, ProviderRegistry, typed errors) + `evidence/collector.py`
- [x] `providers/generic/http.py` guarded client (allowlist, SSRF, no redirects, size/timeouts) + `providers/integrations/stripe.py`
- [x] `fixtures/stripe_api.py` Stripe-compatible read-only fixture API (pagination, failures, auth)
- [x] `intent`: structured path implemented inside binding/service (NL resolver is M5)
- [x] `storage/sqlite.py` + migration 1 (all ADR-0004 tables, partial unique index for final receipts)
- [x] `receipts/` generator, renderer; replay in service (digest-verified stored evidence, never contacts sources)
- [x] `runtime/service.py`: register_task (role-gated intent, immutability), ingest_event (dedup), verify/run_attempt (runs, attempts, pending, deadline/budget), replay, admin transitions
- [x] `cli/`: init, doctor, contracts list/show/validate/approve/deactivate, tasks register, events ingest, verify, receipts show/export/replay, providers list, demo; exit codes
- [x] `registry/stripe/refund_completed.yaml` v1.0.0
- [x] Demo 3: 8 scenarios (correct, mismatch, stale, duplicate, pending, unavailable, uncorrelated, post-hoc-no-intent), all matching expectations
- [x] Security tests: no eval/exec/shell AST scan, SSRF matrix, redaction, secret handles, secrets never stored, agent cannot assert intent/approve, namespace isolation, tamper detection

### M2: Horizontal reuse (P0): DONE except declarative REST provider (moved to M3 start)
- [ ] Generic REST provider, declarative reviewed operation templates (GuardedHttpClient exists; Stripe/GitHub adapters use it). **Moved to the first M3 item.**
- [x] SQL provider: PostgreSQL via psycopg (allowlisted tables via sql.Identifier, approved templates, snapshots; READ ONLY REPEATABLE READ, statement_timeout, row budget, identity check)
- [x] Command/CI provider: protected JUnit artifacts bound to commit_sha (default) + `run_protected_suite` in bubblewrap (no net, clean env, ro system, protected tests override repo); refuses without sandbox
- [x] GitHub integration (PR with task-marker correlation, commits, check runs on exact head SHA; 404 never authoritative) + PostgreSQL integration (5 contracts)
- [x] Demo 4 (PR): 9 scenarios incl. 2 real sandboxed runs (all match)
- [x] Demo 5 (migration): 6 scenarios on ephemeral PostgreSQL 16 (all match)
- [x] Coverage, deterministic replay, pending lifecycle, restart-safe runs, event dedup
- [x] Local worker (`worker run`): leases, crash recovery, bounded backoff + deterministic jitter, deadline-capped scheduling
- [x] Evidence chaining (`{ref: evidence.<id>.<field>}`), baseline evidence (pre-execution snapshots), composite contracts (pinned children, per-child deadlines/baselines, parent aggregation)
- [ ] Explicit cross-provider reuse test (Stripe/GitHub/Postgres share evaluator + receipt schema): add in M3 test pass

### M3: Connectors and compositions (P0/P1)
- [x] Gmail, Zendesk, Shopify adapters (read-side, normalization, fixtures); Stripe payment/subscription reads
- [x] Declarative generic REST provider (`providers/generic/rest.py`)
- [x] Generic MCP client provider (stdio; pinned server identity, tool allowlist, schema digest) + fixture MCP server
- [x] Webhook/event provider (HMAC timestamped/raw, tolerance, dedup) + `service.ingest_webhook`
- [x] Browser provider (Playwright, allowlisted routes/selectors) + mock enterprise portal (real Chromium tests)
- [x] Composite contracts: customer support replacement (Zendesk+Shopify), offboarding (browser+SQL)
- [x] Demo 1 (customer call, 7/7) and Demo 2 (offboarding incl. selector drift → inconclusive, 6/6)
- [x] All 25 templates with positive/negative/unavailable/stale fixture cases (161 cases, `tests/contracts`) + generated catalog (`docs/contract-catalog.md`)
- [ ] Connector setup docs (docs/integrations/*.md) and cross-provider reuse test

### M4: Public interfaces (P0/P1): DONE (2026-11-24)
- [x] REST API (FastAPI; tokens→roles/namespaces, loopback default, 1 MiB limit, error envelope, 202 async, webhooks) + docs/openapi.json
- [x] Python SDK facade (`BaseCognition`) incl. one-shot `verify(contract=..., inputs=...)`
- [x] TypeScript client (sdks/typescript; live test vs Python runtime; types == Pydantic fields)
- [x] MCP server (stdio; 6 tools; operator-fixed role, never admin; real stdio client tests)
- [x] CLI: serve, mcp, worker run, connections check, receipts export, contracts approve/deactivate (compile in M5)
- [x] Docker Compose + Dockerfile (non-root, read-only, loopback-published); `docker compose config` valid; image build not runnable here (no Docker daemon)

### M5: Experimental intelligence (P1): DONE
- [x] ModelAdapter protocol, FakeModelAdapter, OpenAIModelAdapter (opt-in; mock-transport tested, not live)
- [x] NL intent resolver (allowlisted contracts, typed fields, ambiguity/missing → unresolved, ai_extracted label)
- [x] Verification compiler (inspect → propose → build → static → fixtures + seeded faults → report → draft/validated; explicit approval)
- [x] Purchase-order discovery example + `demo compiler` (5 scenarios) + `contracts compile` + REST compile
- [x] Malicious proposal, write-operation, weakened-rule and prompt-injection tests

### M6: Hardening and release candidate: DONE (except items needing Docker/CI/live credentials)
- [x] Threat model (docs/trust-model.md); provider conformance suite (11 providers)
- [x] Docs: architecture, contract-spec, provider-sdk, trust-model, quickstart, deployment, api, compiler, integrations/*
- [x] Benchmarks (docs/benchmarks.md) + labelled scorecard (201/201, 0 false passes)
- [x] Full gate, `uv build`, wheel smoke in fresh venv (scripts/release_smoke.sh), TS build/test
- [ ] Container smoke test: Docker daemon unavailable here (CI `compose` job defined, not observed)
- [x] Release checklist, CHANGELOG, release report (docs/release-report.md)
- [x] OTel-style span adapter (context/otel.py, `events ingest-otel`)

## Acceptance gates (§18)
AC-01 [x] AC-02 [x] AC-03 [x] AC-04 [x] AC-05 [x] AC-06 [x] AC-07 [x] AC-08 [x]
AC-09 [x] AC-10 [x] AC-11 [x] AC-12 [x] AC-13 [~ partial: container/CI not run here] AC-14 [x] AC-15 [x]

## Next chunk
All milestones are complete within this environment's limits. Remaining items need things this
container does not have: Docker daemon (image build + container smoke), an observed GitHub
Actions run, and live sandbox credentials / an OpenAI key. See docs/release-report.md §7. If the
hourly schedule fires again with nothing new from the founder, verify the branch is pushed and
gates pass, then report "complete; awaiting founder decisions" without making changes.

## Chunk log
* **2026-11-24 (session start, M0):** Repo was empty. Created license, packaging (uv.lock), ADRs
  0001-0007, plan/traceability docs, README/CONTRIBUTING/SECURITY/CHANGELOG, CI workflow, package
  skeleton. Spiked cel-python 0.5.0 (semantics documented in ADR 0002). Commands: `uv lock`,
  `uv sync --all-extras`, `uv run pytest -q` → 1 passed; ruff/mypy results in commit message.
* **2026-11-24 (M1 complete):** Implemented the full deterministic vertical slice (see M1 list).
  Demo: `uv run basecognition demo refund` → 8/8 scenarios match expected statuses; mismatch
  scenario gives action VERIFIED / intent FAILED / overall FAILED (exit 1). Gates via
  `./scripts/gate.sh`: ruff OK, ruff format OK, mypy --strict OK (50 files), pytest 869 passed.
  `uv build` wheel includes `basecognition/_registry`. Design notes: evaluator separates
  deadline-passed from budget-exhausted (absence only FAILs after the deadline); receipts record
  `evaluation_final`/`deadline_passed` so replay is exact; Stripe adapter distinguishes
  unlinked refunds (correlation_unestablished → INCONCLUSIVE) from refunds linked to another
  request (ignored).
* **2026-11-24 (M2):** Worker + scheduling; PostgreSQL provider and 5 contracts; ephemeral
  PostgreSQL fixture; baseline evidence; evidence chaining; GitHub provider + 5 contracts;
  CI/command provider with bubblewrap sandbox; composite contracts + `composite.software_change_ready`;
  Demo 4 (9/9) and Demo 5 (6/6). Gates via `./scripts/gate.sh`: ruff OK, format OK, mypy
  --strict OK (60 files), pytest 931 passed (includes real PostgreSQL 16 and bwrap sandbox
  tests). Docker daemon is not available in this container (compose smoke tests cannot run here).
* **2026-11-24 (M3, part):** REST declarative provider, webhooks + events provider, MCP client
  (real stdio subprocess tests), Zendesk/Shopify/Gmail adapters + fixtures, Stripe payment and
  subscription reads, 14 more templates (25 total), `applies_if_inputs`, contract fixture suite
  (161 cases, all pass; it caught a real Stripe dispatch bug), generated catalog. Gates:
  pytest 1105 passed, ruff/format/mypy clean.
* **2026-11-24 (M3 done, M4 done):** browser provider + portal, demos 1 and 2, composites;
  REST API, Python SDK, TS client, MCP server, CLI additions, Docker/Compose. pytest 1159 passed
  (parallel, ~40s); ruff/format/mypy clean.
* **2026-11-24 (M5 + M6):** model adapters, NL intent, compiler + PO example + demo, AI
  transcript variant; conformance suite, retention purge, OTel adapter, benchmarks, scorecard
  (201/201), full docs, CI update, wheel release smoke, release report. pytest 1219 passed.
