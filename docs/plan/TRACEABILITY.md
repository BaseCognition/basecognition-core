# Requirements traceability matrix

Maps brief requirements to implementing modules and tests. Status: `planned`, `partial`, `done`
(done = implemented **and** covered by a passing test). Updated each chunk.

| Req | Summary | Module(s) | Test(s) | Status |
|---|---|---|---|---|
| §4.1 | Context ingest, event dedup, untrusted agent fields | `context/` | `tests/unit/context/` | planned |
| §4.2 | Intent resolver: priority order, origin labels, ambiguity | `intent/` | `tests/unit/intent/` | planned |
| §4.3 | Registry: versions, statuses, digests, alias resolution, revocation | `contracts/registry.py` | `tests/unit/contracts/test_registry.py` | planned |
| §4.4 | Experimental compiler (draft only, approval required) | `compiler/` | `tests/unit/compiler/`, `examples/compiler_discovery` | planned |
| §4.5 | Validator: schema, expression compile, lint, fixtures, approval | `contracts/validator.py` | `tests/unit/contracts/test_validator.py` | planned |
| §4.6 | Immutable instantiation, typed binding | `contracts/binding.py` | `tests/unit/contracts/test_binding.py` | planned |
| §4.7 | Evidence planning/collection, completeness, provenance | `evidence/` | `tests/unit/evidence/` | planned |
| §4.8 | Deterministic evaluator, CEL subset, no eval | `engine/` | `tests/unit/engine/` | planned |
| §4.9 | Receipts, SQLite storage, replay | `receipts/`, `storage/` | `tests/unit/receipts/`, `tests/unit/storage/` | planned |
| §5 | Three scopes, claim types, causation | `models/`, `engine/` | `tests/unit/engine/test_scopes.py` | planned |
| §6 | Contract format, composition | `contracts/`, `registry/` | `tests/contracts/` | planned |
| §7 | Provider SDK, manifests, typed errors, conformance | `evidence/provider.py`, `providers/` | `tests/integration/test_provider_conformance.py` | planned |
| §7.1 | Six generic connectors with boundaries | `providers/generic/` | `tests/integration/`, `tests/security/` | planned |
| §7.2 | Six application integrations | `providers/integrations/` | `tests/integration/` | planned |
| §8.1 | Status enums and aggregation truth table | `engine/aggregation.py` | `tests/unit/engine/test_aggregation.py` | planned |
| §8.2 | Missing vs negative evidence | `engine/evaluator.py` | `tests/unit/engine/test_evidence_semantics.py` | planned |
| §8.3 | Scheduler lifecycle, injectable clock, recovery | `runtime/scheduler.py` | `tests/unit/runtime/` | planned |
| §8.4 | Correlation and event handling | `evidence/correlation.py` | `tests/unit/evidence/test_correlation.py` | planned |
| §9 | Receipt schema, canonical hashing | `receipts/`, `canonical.py` | `tests/unit/test_canonical.py` | planned |
| §10 | 25 application templates | `registry/*` | `tests/contracts/` | planned |
| §11 | Five end-to-end demos | `examples/`, `cli demo` | `tests/e2e/` | planned |
| §12 | Python SDK, TS SDK, REST, CLI, MCP | `sdk/`, `sdks/typescript`, `api/`, `cli/`, `mcp_server/` | `tests/integration/test_interfaces*.py` | planned |
| §13 | Security controls | `security/`, providers | `tests/security/` | planned |
| §16 | Test strategy | all | all | planned |
| §17 | Documentation | `docs/` | doc example tests | planned |
