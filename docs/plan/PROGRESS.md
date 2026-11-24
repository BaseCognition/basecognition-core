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

### M1: Deterministic vertical slice (P0)
- [ ] `models/`: strict Pydantic models: TaskContext, ToolEvent, ExpectedOutcome, ContractTemplate (+Input/Evidence/Assertion/Correlation/Temporal specs), ContractInstance, EvidenceRequest, EvidenceEnvelope, AssertionResult, OutcomeResult, VerificationReceipt; status enums (§8.1); scopes; claim types; intent origin kinds
- [ ] `canonical.py`: canonical JSON + sha256 digests (ADR 0004) with tests (NaN rejection, ordering, timestamps)
- [ ] `contracts/loader.py`: safe YAML with duplicate-key rejection, unknown-field rejection, schema_version check
- [ ] `engine/expressions.py`: cel-python wrapper, subset limits, allowlist, error classification (ADR 0002) + exhaustive tests
- [ ] `engine/aggregation.py`: explicit truth tables for assertion→outcome→receipt (§8.1) + table-driven + hypothesis property tests
- [ ] `engine/evaluator.py`: evaluate contract instance against evidence snapshot (prereqs, required/optional, transient_when, completeness, correlation)
- [ ] `contracts/registry.py`: versioned registry, statuses (draft/validated/approved/deprecated/revoked), digest conflict detection, alias resolution keyed by trusted provider+namespace+operation+schema version
- [ ] `contracts/binding.py`: typed input binding, immutable ContractInstance
- [ ] `evidence/provider.py`: EvidenceProvider protocol, ProviderManifest, CollectionContext, typed error classes, provider registry
- [ ] `providers/generic/rest.py` (minimal) + `providers/integrations/stripe.py` normalization (fixture-backed via httpx MockTransport or local fixture server)
- [ ] `intent/resolver.py`: structured intent path (no model), origin labelling; agent claims never authoritative
- [ ] `storage/sqlite.py` + migrations (all tables in ADR 0004)
- [ ] `receipts/`: generator + human renderer + replay from stored snapshot
- [ ] `runtime/service.py`: application service (register_task, ingest_event, verify, get_receipt, replay)
- [ ] `cli/`: `init`, `contracts list/show/validate`, `tasks register`, `events ingest`, `verify`, `receipts show/replay`, `demo refund --scenario ...`; exit codes 0/1/2/3/4/5
- [ ] `registry/stripe/refund_completed.yaml` (v1.0.0)
- [ ] Demo 3 scenarios: correct_100, mismatch_50 (action PASS / intent FAIL / overall FAILED), stale_old_refund, duplicate, pending, unavailable/uncorrelated
- [ ] Security tests: no eval, malformed/duplicate-key YAML, agent cannot overwrite intent, missing evidence never VERIFIED, no model call when AI disabled

### M2: Horizontal reuse (P0)
- [ ] Generic REST provider complete (allowlist, SSRF guard incl. DNS/IP + redirect re-validation, pagination, bounded retries, auth refs)
- [ ] SQL provider (PostgreSQL via psycopg; read-only txn, statement_timeout, row limits, approved templates; SQLite for fixtures)
- [ ] Command/CI provider (CI artifact reader primary; local runner disabled unless isolation verified)
- [ ] GitHub integration + PostgreSQL integration
- [ ] Demo 4 (PR): positive, failing protected test, removed tests, stale green on other SHA, missing check
- [ ] Demo 5 (migration): positive, missing rows, same-count-wrong-values, duplicate keys, unknown watermark → inconclusive
- [ ] Event/correlation model, coverage, deterministic replay, persisted scheduler (injectable clock, backoff/jitter, deadlines, crash recovery, dedup), pending lifecycle
- [ ] Test proving Stripe/GitHub/Postgres share evaluator + receipt schema

### M3: Connectors and compositions (P0/P1)
- [ ] Gmail, Zendesk, Shopify adapters (read-side, normalization, scopes docs)
- [ ] Generic MCP client provider (stdio; pinned server/tool identity) + fixture MCP server
- [ ] Webhook/event provider (signature verification, replay protection, dedup)
- [ ] Browser provider (Playwright, allowlisted routes/selectors) + mock enterprise portal
- [ ] Composite contracts: customer support replacement (Zendesk+Shopify), offboarding (browser+SQL)
- [ ] Demo 1 (customer call) and Demo 2 (offboarding incl. selector drift → inconclusive)
- [ ] All 25 templates (§10) with positive/negative/unavailable/stale fixtures + generated catalog
- [ ] Permission, pagination, stale/duplicate, cross-source tests; connector setup docs (docs/integrations/)

### M4: Public interfaces (P0/P1)
- [ ] REST API (FastAPI, all §12.3 endpoints, agent vs admin tokens, loopback default, size limits, error envelope, 202 async)
- [ ] Python SDK facade (`BaseCognition`) incl. one-shot `verify(contract=..., inputs=...)`
- [ ] TypeScript SDK (sdks/typescript) with schema consistency tests
- [ ] MCP server (stdio; register_task, ingest_event, verify_task, get_receipt, list_contracts, get_contract)
- [ ] Complete CLI (doctor, contracts approve/compile, providers list, connections check, receipts export, worker run)
- [ ] Docker Compose + Dockerfile (non-root) + fixture services; quickstart

### M5: Experimental intelligence (P1)
- [ ] ModelAdapter protocol, FakeModelAdapter, OpenAIModelAdapter (opt-in)
- [ ] NL intent resolver (labelled derivation, ambiguity → unresolved, invalid output safe)
- [ ] Verification compiler: inspect → draft → static validation → fixture/fault tests → report → explicit approval
- [ ] Purchase-order API example: generate draft, seeded faults caught, approve, rerun with AI disabled
- [ ] Malicious generated contract / prompt-injection-in-docs tests

### M6: Hardening and release candidate
- [ ] Threat model doc complete; provider conformance suite across all providers
- [ ] Docs: architecture, contract-spec, provider-sdk, trust-model, quickstart, deployment, api, compiler, integrations/*
- [ ] Benchmarks (local, reproducible) + labelled fixture scorecard (false pass/fail counts)
- [ ] Full gate run, package build (`uv build`), TS build, container smoke test (or documented as not runnable)
- [ ] Release checklist, CHANGELOG, §21 final report

## Acceptance gates (§18)
AC-01 [ ] AC-02 [ ] AC-03 [ ] AC-04 [ ] AC-05 [ ] AC-06 [ ] AC-07 [ ] AC-08 [ ]
AC-09 [ ] AC-10 [ ] AC-11 [ ] AC-12 [ ] AC-13 [ ] AC-14 [ ] AC-15 [ ]

## Next chunk
Start M1, first half: `models/` (all core models + enums), `canonical.py`, `contracts/loader.py`,
`engine/expressions.py`, `engine/aggregation.py` with their unit tests. Keep each module small and
fully typed; aim for exhaustive tests on expressions and aggregation (they are trust-critical).

## Chunk log
* **2026-11-24 (session start, M0):** Repo was empty. Created license, packaging (uv.lock), ADRs
  0001-0007, plan/traceability docs, README/CONTRIBUTING/SECURITY/CHANGELOG, CI workflow, package
  skeleton. Spiked cel-python 0.5.0 (semantics documented in ADR 0002). Commands: `uv lock`,
  `uv sync --all-extras`, `uv run pytest -q` → 1 passed; ruff/mypy results in commit message.
