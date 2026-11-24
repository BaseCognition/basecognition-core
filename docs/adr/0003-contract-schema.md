# ADR 0003: Declarative contract schema v1

* Status: Accepted (2026-11-24)

## Decision
* Contracts are YAML or JSON documents with `schema_version: 1`, validated by strict Pydantic models
  (unknown fields rejected), with JSON Schema exported to `registry/schemas/`.
* YAML is loaded with a safe loader that also **rejects duplicate keys**.
* Parameter bindings use an explicit reference object `{ref: "inputs.payment_id"}` or a literal
  `{value: ...}`. No string interpolation into queries, URLs or code, ever.
* A contract has: identity (`id`, semver `version`), `claim_type`
  (`state_holds | state_transition | execution_correlated`), typed `inputs`, `evidence` specs
  (provider, connection, operation, typed parameters, required, completeness and correlation
  requirements), `assertions` (scope `action|intent|policy`, required flag, prerequisites, CEL
  expression, optional `transient_when`), `correlation`, `temporal`, `limitations`.
* Content digest: SHA-256 over canonical JSON (see ADR 0004) of the parsed model. Duplicate
  `id@version` with a differing digest is a registry conflict.
* Composite contracts reference pinned child `id@version` and bind inputs; no DAG/orchestration.

## Consequences
Contracts are data, auditable and diffable. Anything a contract can do is bounded by registered
provider operations and the expression subset.
