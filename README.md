# BaseCognition Core

**AI executes. BaseCognition verifies.**

BaseCognition Core is open-source, independent verification infrastructure for autonomous
systems. It records what was *supposed* to happen, reads evidence from the authoritative systems
of record with its own read-only credentials, and evaluates that evidence against deterministic,
versioned contracts. Every run produces a **verification receipt** that states what was
established, what failed, what is pending and what cannot be verified.

> **Status: 0.1.0 pre-release.** Everything below is implemented and tested offline against
> fixtures and local services (PostgreSQL, Chromium, bubblewrap, a stdio MCP server). **No
> integration has been live-tested against a real SaaS account**, and nothing here is
> production-certified or security-audited.

## Why

A customer asks an agent for a $100 refund. The agent calls a payment tool for $50. The processor
returns success, and the agent says the issue is resolved. The tool call succeeded, but the
customer's intended outcome failed:

```console
$ basecognition demo refund --scenario partial_amount_mismatch
STATUS  FAILED
  action  VERIFIED      All 3 required action checks passed.
  intent  FAILED        Failed: requested_amount_matches.
  [FAIL] intent requested_amount_matches: condition_not_met  expected=10000 observed=5000
```

BaseCognition never collapses three different questions into one verdict:

| Scope | Question |
|---|---|
| **Action** | Did the source perform exactly the operation the agent attempted? |
| **Intent** | Does the observed state satisfy the original, authorized request? |
| **Policy** | Does it satisfy configured business constraints? |

## Quickstart (offline, ~2 minutes after `uv sync`)

```bash
uv sync --all-extras
uv run basecognition demo refund        # 8 refund scenarios: action vs intent, stale, duplicate, pending...
uv run basecognition demo support       # voice-agent replacement + ticket (Zendesk + Shopify composite)
uv run basecognition demo pr            # PR + required checks + protected tests (2 runs in a bwrap sandbox)
uv run basecognition demo migration     # source/target reconciliation on a disposable PostgreSQL
uv run basecognition demo offboarding   # portal via Playwright + SQL grants, selector drift
uv run basecognition demo compiler      # experimental: unfamiliar API -> validated draft -> approval
```

See [`docs/quickstart.md`](docs/quickstart.md) for prerequisites and your first own task.

## Implemented

* **Engine:** one deterministic runtime. Restricted CEL dialect (`cel-subset/1`), explicit status
  truth tables, evidence usability (absence vs missing, completeness, staleness, correlation,
  transient states, deadline vs polling budget), and composites with optional children.
* **Contracts:**
  * versioned registry with a draft → validated → approved → deprecated/revoked lifecycle
  * **25 application templates** (Stripe 5, GitHub 5, PostgreSQL 5, Zendesk 3, Shopify 4,
    Gmail 3), each with positive/negative/unavailable/stale fixture cases (160 cases), plus 3
    composites; see [`docs/contract-catalog.md`](docs/contract-catalog.md)
  * baselines, evidence chaining, static validator and linter
* **Evidence providers:**
  * application adapters: Stripe, GitHub, PostgreSQL, Zendesk, Shopify, Gmail
  * generic connectors: declarative REST/OpenAPI, SQL, Playwright browser, command/CI
    (protected artifacts; bubblewrap-sandboxed protected test runs), MCP client, signed webhooks
* **Runtime:**
  * persisted runs and attempts, local worker (leases, bounded backoff, crash recovery)
  * immutable receipts with digests, deterministic replay from stored evidence, retention purge
* **Interfaces:** CLI, REST API (role tokens, namespaces, loopback default), Python SDK,
  TypeScript client, MCP server, Docker Compose.
* **Security:** read-only operation allowlists, SSRF guards, parameterized SQL in read-only
  transactions, sandboxed execution, secret handles and redaction, and no telemetry. See
  [`docs/trust-model.md`](docs/trust-model.md).

## Experimental (opt-in, off by default)

* Natural-language intent extraction (labelled `ai_extracted`; unresolved rather than guessed).
* Verification Compiler: draft contracts from an unfamiliar API's OpenAPI document, validated with
  developer fixtures and seeded faults. Approval always stays a human/admin action.
* Real model adapter: OpenAI (not live-tested). A deterministic fake adapter is used offline.

## Not in this release (future)

Hosted service, SSO/RBAC, multi-tenancy, managed connectors and worker fleets, cloud audit
stores, signed receipts, distributed scheduling, advanced automated discovery, additional
databases, robotics and physical evidence. Core has no cloud dependency, licensing gate or
telemetry.

## What a VERIFIED receipt does and does not prove

It proves that every *required* check in the requested scopes passed against evidence that BaseCognition
itself read, that the evidence was correlated to this task as the contract demands, and that the
contract version was pinned and approved. It does **not** prove anything outside the declared
expected outcomes and the evidence sources, such as delivery, customer satisfaction, deployment,
bank settlement or code correctness. Each contract lists these limitations, and receipts repeat
them. An honest INCONCLUSIVE is preferred over an unsupported VERIFIED.

## How it differs from evaluation, observability and orchestration

* **Not an agent evaluator or LLM judge:** verdicts come from independent evidence and
  deterministic rules, not from a model's opinion.
* **Not observability:** traces are untrusted context. The authoritative system is consulted
  directly.
* **Not orchestration:** BaseCognition never executes, retries or rolls back business actions.
  Evidence polling is not action retry.

## Documentation

[Architecture](docs/architecture.md) · [Contract spec](docs/contract-spec.md) ·
[Interfaces](docs/api.md) · [Provider SDK](docs/provider-sdk.md) ·
[Integrations](docs/integrations/README.md) · [Trust model](docs/trust-model.md) ·
[Deployment](docs/deployment.md) · [AI features](docs/compiler.md) ·
[Benchmarks](docs/benchmarks.md) · [Scorecard](docs/scorecard.md) · [ADRs](docs/adr/) ·
[Release checklist](docs/release-checklist.md)

## Development

```bash
uv sync --all-extras
./scripts/gate.sh            # ruff, ruff format --check, mypy --strict, pytest -n auto
```

Contributions: [`CONTRIBUTING.md`](CONTRIBUTING.md). Security: [`SECURITY.md`](SECURITY.md).
License: Apache-2.0 ([`LICENSE`](LICENSE), [`NOTICE`](NOTICE)).
