# Contributing to BaseCognition Core

Thanks for helping build verification infrastructure people can trust.

## Ground rules
* Trust-critical paths (expression evaluation, aggregation, correlation, providers, receipts) need
  tests for the negative and unavailable cases, not just the happy path.
* Never add a code path that turns missing, stale, incomplete or uncorrelated evidence into `PASS`.
* No `eval`/`exec`, no shell string interpolation, no arbitrary URLs/SQL from agents or models.
* No credentials, customer data or live-system mutations in tests or fixtures.
* Third-party contributions are reviewed; nothing is auto-executed from contributed content.

## Workflow
```bash
uv sync --all-extras
uv run ruff check && uv run ruff format --check
uv run mypy src
uv run pytest -q
```

## Contributing a contract
Add `registry/<provider>/<name>.yaml`, then fixtures under `tests/fixtures/contracts/<id>/` covering
positive, negative, unavailable/incomplete, and stale/wrong-identity (for correlated claims). Document
what the contract cannot establish in `limitations`.

## Contributing a provider
Implement the `EvidenceProvider` protocol, declare a `ProviderManifest` (read-only operations only),
pass the provider conformance suite, and document scopes and limitations in `docs/integrations/`.

## Licensing
By contributing you agree your contributions are licensed under Apache-2.0.
