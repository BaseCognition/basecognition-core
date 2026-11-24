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
