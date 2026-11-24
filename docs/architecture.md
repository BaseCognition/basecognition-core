# Architecture

```
Context → Intent → Contract → Evidence → Verify → Receipt
```

BaseCognition Core is one Python package with **one** application service
(`runtime/service.py`) that every interface calls: the CLI, the REST API, the Python SDK, the
MCP server and (through REST) the TypeScript client. There is one engine, one contract
specification, one provider interface and one receipt format.

```mermaid
flowchart TD
    A[Agents / workflows] -->|register intent, events| S[VerificationService]
    CLI & REST & SDK & MCP --> S
    S --> R[Contract registry (SQLite, versioned, approval lifecycle)]
    S --> B[Binding: typed inputs → immutable ContractInstance]
    S --> C[Evidence collector]
    C --> P[Provider registry: stripe, github, postgres, zendesk, shopify, gmail,
            rest, mcp, browser, ci, events]
    P --> X[(Authoritative systems: read-only)]
    S --> E[Deterministic evaluator: cel-subset/1 + truth tables]
    E --> G[Receipt generator]
    G --> D[(SQLite: tasks, events, instances, runs, attempts,
            evidence snapshots, baselines, receipts, webhook events)]
    W[Local worker] -->|due runs, leases| S
    M[Optional model adapter] -.->|intent extraction, compiler drafts only| S
```

## Planes

* **Configuration plane:** connections (secret *handles*, allowlisted hosts and operations),
  contract import/validation/approval, the experimental compiler. Approval is admin-only.
* **Runtime plane:** register task → ingest events → verification attempts (collect, evaluate,
  receipt) → pending polling by the worker → terminal receipt. Once a contract instance and an
  evidence snapshot are fixed, evaluation never calls a model.

## Module map

| Module | Responsibility |
|---|---|
| `models/` | Strict Pydantic models: task, events, contracts, instances, evidence, receipts, enums |
| `canonical.py` | Canonical JSON + SHA-256 digests |
| `contracts/` | Safe loader, registry + lifecycle, binding/instantiation, static validator |
| `engine/` | Restricted CEL wrapper, evaluator (evidence usability, correlation, staleness, deadlines), aggregation truth tables |
| `evidence/` | Provider SDK, collector (allowlists, chaining, never raises) |
| `providers/` | Generic (REST, SQL via postgres, browser, command/CI, MCP client, events) and application adapters |
| `runtime/` | Application service, scheduling policy, worker |
| `receipts/` | Receipt generation and rendering (replay lives in the service) |
| `storage/` | SQLite store + numbered migrations |
| `security/` | Roles, secret handles + redaction, webhook authentication |
| `intent/`, `llm/`, `compiler/` | Optional, opt-in model-assisted intent extraction and draft compilation |
| `api/`, `cli/`, `mcp_server/`, `sdk/` | Transports |
| `fixtures/`, `demos/` | Offline fixture systems and the six demos |

## Key semantics

* **Three scopes** (action, intent, policy) are evaluated and reported separately; a verified
  action never implies a verified task.
* **Status precedence** everywhere: FAILED > INCONCLUSIVE/UNSUPPORTED > PENDING > VERIFIED
  (`engine/aggregation.py`). Optional checks/outcomes are reported but never change a status.
* **Deadline vs budget:** absence of an expected record or a still-transient state can only
  become FAILED after the contract deadline; an exhausted polling budget yields INCONCLUSIVE.
* **Immutability:** registered intent, pinned contract digests, instances, baselines and terminal
  receipts are never rewritten; new runs create linked receipts.
* **Replay** re-evaluates stored, digest-checked evidence with the recorded evaluation context and
  never contacts a source.

See `docs/adr/` for the decisions behind these choices.
