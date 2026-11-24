# BaseCognition Core

**AI executes. BaseCognition verifies.**

BaseCognition Core is open-source, independent verification infrastructure for autonomous systems.
It observes a task, determines what outcome was *supposed* to happen, independently reads evidence
from the authoritative systems of record, and evaluates that evidence against deterministic,
versioned contracts. The result is a **verification receipt** that says what was established,
what failed, what is still pending and what cannot be verified.

> **Status: pre-release (0.1.0, under active construction).** This README only lists capabilities
> that exist in the repository. See [`docs/plan/PROGRESS.md`](docs/plan/PROGRESS.md) for the live
> milestone checklist. Nothing here is production-certified, and no integration has been
> live-tested against a real SaaS account.

## Why

A customer asks an agent for a $100 refund. The agent calls a payment tool for $50. The processor
returns success, and the agent reports "resolved". The tool call succeeded; the customer's intended
outcome failed. Traces, HTTP 200s and LLM judgments do not establish what happened in the real
system. BaseCognition separates three questions and never collapses them into one unexplained verdict:

| Scope | Question |
|---|---|
| **Action** | Did the source perform the exact operation the agent attempted? |
| **Intent** | Does the observed state satisfy the original, authorized request? |
| **Policy** | Does it satisfy configured business constraints? |

## Mental model

```
Context → Intent → Contract → Evidence → Verify → Receipt
```

* **One** generic engine, **one** contract specification, **one** provider interface, **one** receipt format.
* Evidence evaluation is deterministic (a restricted CEL dialect). No model is called once a contract
  instance and evidence snapshot are fixed. Optional, opt-in AI exists only for intent extraction and
  draft contract compilation, and never approves anything.
* An honest `INCONCLUSIVE` is more valuable than an unsupported `VERIFIED`.

## What BaseCognition does not do

It does not plan, execute, retry, roll back or orchestrate business actions. Evidence polling is not
action retry. It is not an agent evaluator, observability tool or LLM judge.

## Quickstart (offline, no credentials)

```bash
uv sync --all-extras
uv run basecognition demo refund                       # all refund scenarios
uv run basecognition demo refund --scenario partial_amount_mismatch
uv run basecognition demo pr          # GitHub + CI fixtures; 2 scenarios run tests in a bubblewrap sandbox
uv run basecognition demo migration   # needs local PostgreSQL server binaries (ephemeral cluster)
```

The refund demo runs the real runtime (contract loader, provider adapter, evaluator, receipt
store) against a local Stripe-compatible **fixture** API. The headline scenario: the customer
asked for $100, the agent refunded $50, and the processor reported success. The receipt says
**action VERIFIED, intent FAILED, overall FAILED**. Exit codes: 0 verified, 1 failed,
2 usage/config error, 3 pending, 4 inconclusive, 5 unsupported.

Using the Python service directly:

```python
from basecognition.app import build_service
from basecognition.config import load_config

svc = build_service(load_config("basecognition.yaml"))
svc.register_task(
    task_id="task_456",
    contract="stripe.refund_completed@1.0.0",
    intent={
        "payment_id": "pi_123",
        "request_id": "req_9",
        "requested_amount_minor": 10000,
        "currency": "usd",
        "requested_at": "2026-11-24T12:00:00Z",
    },
)
svc.ingest_event(
    "task_456",
    {
        "event_id": "e1",
        "operation": "stripe.refund",
        "arguments": {"payment_id": "pi_123", "amount_minor": 5000},
    },
)
receipt = svc.verify("task_456")
print(receipt.status, [(c.check_id, c.verdict) for c in receipt.checks])
```

## Implemented so far

* Strict typed models, canonical hashing, safe contract loader, versioned SQLite registry.
* Deterministic evaluator on a restricted CEL dialect with explicit status truth tables.
* Read-side providers (fixture-tested only; **none live-tested**): Stripe, GitHub,
  PostgreSQL (real local server in tests), CI artifacts and sandboxed protected test runs
  (bubblewrap). Guarded HTTP client (host allowlist, SSRF checks, no redirects), secret
  handles and redaction.
* Composite contracts, evidence chaining, baseline (pre-execution) evidence, local worker.
* Persisted runs, attempts, evidence snapshots and immutable receipts; deterministic replay.
* CLI: `init`, `doctor`, `contracts list|show|validate|approve|deactivate`, `tasks register`,
  `events ingest`, `verify`, `receipts show|export|replay`, `providers list`, `demo`.

Everything else in the v1 scope (other connectors, the other four demos, REST, MCP, the SDK and
the experimental compiler) is tracked in `docs/plan/PROGRESS.md`.

## Development

```bash
uv sync --all-extras
uv run pytest -q
uv run ruff check
uv run mypy src
```

Python 3.12+ is required. See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md).

## License

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
