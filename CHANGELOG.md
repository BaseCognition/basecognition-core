# Changelog

All notable changes to this project are documented here. Format: Keep a Changelog; versioning: SemVer.

## [0.1.0] - unreleased (pre-release; not published)

### Added
- Deterministic verification runtime: strict models, canonical hashing, safe contract loader,
  restricted CEL dialect `cel-subset/1`, evaluator with evidence usability, correlation,
  staleness, transient/deadline/budget semantics, explicit status truth tables, composites.
- Versioned contract registry with draft/validated/approved/deprecated/revoked lifecycle and
  audit; static validator/linter; 25 application templates, 3 composites, 1 example contract;
  160 contract fixture cases; generated catalog.
- Evidence providers: Stripe, GitHub, PostgreSQL, Zendesk, Shopify, Gmail; generic REST/OpenAPI,
  SQL, Playwright browser, command/CI (protected artifacts + bubblewrap sandbox), MCP client,
  signed webhooks/events. Baselines and evidence chaining.
- SQLite storage (3 migrations), persisted runs/attempts, local worker with leases and backoff,
  immutable receipts, deterministic replay, retention purge.
- Interfaces: CLI, REST API (FastAPI), Python SDK, TypeScript client, MCP server, Docker Compose.
- Six offline demos: refund, support (Zendesk + Shopify, incl. AI-intent variant), PR (incl.
  sandboxed runs), migration (PostgreSQL), offboarding (browser + SQL), compiler.
- Experimental, opt-in: natural-language intent extraction, Verification Compiler, OpenAI
  adapter (mock-transport tested only), deterministic fake model adapter.
- Docs: architecture, contract spec, trust model, provider SDK, integrations, API, deployment,
  AI features, ADRs 0001-0007, benchmarks, scorecard, release checklist.
