# ADR 0002: Assertion expression evaluator

* Status: Accepted (2026-11-24)

## Context
Assertions must be typed, bounded, side-effect free and deterministic. Python `eval`/`exec` and
arbitrary code in YAML are forbidden. The brief prefers CEL or an equivalent restricted evaluator.

## Options considered
1. **cel-python 0.5.0** (pure Python CEL implementation, Apache-2.0).
2. A hand-written restricted evaluator.
3. A Rust/Go CEL binding (extra native toolchain; rejected for v1 portability).

Spike results (2026-11-24, cel-python 0.5.0): member access on a missing key raises
`CELEvalError` (it is not coerced to false); `int == double` raises a no-overload error (strict
typing); `size()`, `timestamp()` comparisons work; evaluation of a compiled program is about 0.3 ms.

## Decision
Use **cel-python 0.5.0, pinned**, behind a BaseCognition wrapper (`basecognition.engine.expressions`)
that enforces a documented **subset** ("cel-subset/1"):

* Expressions are compiled once at contract validation time; the AST is walked to enforce
  limits (max source length, AST depth, node count) and an allowlist of functions and macros.
  Unknown functions are rejected at validation, not at runtime.
* Activation roots are restricted to `inputs`, `evidence`, `baseline`, `policy`, `task`, `now`.
* Money is integer minor units only; floating-point evidence values are rejected by normalization
  for money fields; NaN/Infinity rejected everywhere.
* Error classification: missing field/evidence → `UNKNOWN` (never `FAIL`); type mismatch or
  no-overload → `UNKNOWN` with reason `type_error` (a contract/evidence error, not a business
  failure); a non-boolean result → `UNKNOWN` with reason `non_boolean_result`.
* Evaluation receives a fixed `now` value; there is no clock access inside predicates.

## Consequences
Real CEL syntax and semantics for contract authors, portable to other CEL implementations later.
cel-python is a small project; we pin it, test our subset's semantics exhaustively
(`tests/unit/engine`), and can swap the backend behind the wrapper if needed.
