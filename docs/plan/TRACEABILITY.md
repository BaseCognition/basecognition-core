# Requirements traceability matrix

Status: `done` = implemented **and** covered by passing tests in this repository (offline).
"Live" provider testing has not been performed for any integration.

| Req | Summary | Module(s) | Test(s) | Status |
|---|---|---|---|---|
| §4.1 | Context ingest, dedup, untrusted agent fields, post-hoc | `runtime/service.py`, `models/task.py` | `tests/unit/runtime/test_service.py` | done (minimal OTel-style span adapter: `context/otel.py`) |
| §4.2 | Intent priority, origin labels, NL opt-in, ambiguity | `contracts/binding.py`, `intent/` | `tests/unit/intent/`, `test_service.py` | done |
| §4.3 | Registry, statuses, digests, aliases, revocation | `contracts/registry.py` | `tests/unit/contracts/test_registry.py` | done |
| §4.4 | Experimental compiler (draft only) | `compiler/` | `tests/unit/compiler/` | done (experimental) |
| §4.5 | Validator: schema, CEL, lint, fixtures, faults, approval | `contracts/validator.py`, `compiler/compiler.py` | loader/registry/compiler tests | done |
| §4.6 | Immutable instantiation, typed binding | `contracts/binding.py`, `models/instance.py` | evaluator/service tests | done |
| §4.7 | Collection, completeness, provenance, baselines, chaining | `evidence/collector.py` | provider + integration tests | done |
| §4.8 | Deterministic evaluator, no eval | `engine/` | `tests/unit/engine/`, `tests/security/` | done |
| §4.9 | Receipts, storage, replay, retention | `receipts/`, `storage/`, `runtime/service.py` | service, CLI tests | done |
| §5 | Three scopes, claim types, causation | `engine/evaluator.py` | evaluator + e2e | done |
| §6 | Contract format, composition | `models/contract.py`, `registry/` | `tests/contracts/`, e2e composites | done |
| §7 | Provider SDK, manifests, typed errors, conformance | `evidence/provider.py` | `tests/integration/test_provider_conformance.py` | done |
| §7.1 | Six generic connectors | `providers/generic/` | REST/webhook, MCP, browser, sandbox, postgres tests | done |
| §7.2 | Six application integrations | `providers/integrations/` | contract cases, provider tests | done (fixture-tested; not live) |
| §8.1 | Status enums, truth tables | `engine/aggregation.py` | `test_aggregation.py` (exhaustive + property) | done |
| §8.2 | Missing vs negative evidence | `engine/evaluator.py` | `test_evaluator.py`, contract cases | done |
| §8.3 | Scheduler, injectable clock, recovery | `runtime/worker.py`, `scheduling.py` | `test_worker.py` | done |
| §8.4 | Correlation, events, signatures, dedup | providers, `security/webhooks.py` | webhook + correlation tests | done |
| §9 | Receipt schema, canonical hashing, replay | `receipts/`, `canonical.py` | `test_canonical.py`, replay tests | done (signing: future) |
| §10 | 25 application templates | `registry/` | `tests/contracts/test_contract_catalog.py` | done |
| §11 | Five end-to-end demos (+compiler) | `demos/` | `tests/e2e/` | done |
| §12 | Python SDK, TS SDK, REST, CLI, MCP | `sdk/`, `sdks/typescript`, `api/`, `cli/`, `mcp_server/` | integration tests incl. live TS + stdio MCP | done |
| §13 | Security controls | `security/`, providers | `tests/security/`, integration | done (no external audit) |
| §14/15 | Stack, layout | repo | n/a | done |
| §16 | Test strategy, benchmarks, scorecard | `tests/`, `scripts/` | 1200+ tests; `docs/scorecard.md` | done |
| §17 | Documentation | `docs/`, README | n/a | done |
| §18 | Acceptance gates | see `docs/release-report.md` | | see report |
