# Interfaces: REST, Python SDK, TypeScript, CLI, MCP

All interfaces call the same `VerificationService`; verdicts are identical across them.

## REST (`basecognition serve`)

Binds `127.0.0.1:8787` by default. Remote binding requires API tokens. The OpenAPI document is
`docs/openapi.json` (regenerate with `uv run python scripts/export_openapi.py`).

| Endpoint | Role | Purpose |
|---|---|---|
| `GET /healthz`, `GET /readyz` | none | Health |
| `POST /v1/tasks` | agent (no intent) / intent_authority | Register task + immutable intent |
| `POST /v1/tasks/{id}/events` | any | Ingest an untrusted tool event (dedup by event id) |
| `POST /v1/tasks/{id}/verify` | any | `{"wait": true}` → 200 + receipt; `{"wait": false}` → 202 `{run_id}` |
| `GET /v1/runs/{id}` | any | Run lifecycle |
| `GET /v1/receipts/{id}` | any | Receipt |
| `POST /v1/receipts/{id}/replay` | any | Replay from stored evidence (no source calls) |
| `GET /v1/contracts`, `GET /v1/contracts/{id}/{version}` | any | Registry |
| `POST /v1/contracts/validate`, `/compile`, `/{id}/{version}/approve` | **admin only** | Contract administration |
| `POST /v1/webhooks/{source_id}` | signature | Authenticated webhook ingestion |

HTTP status describes the API call. The verification verdict is `receipt.status`. Errors use
`{"error": {"code", "message", "details"}}`. Bodies over 1 MiB are rejected with 413.

```yaml
# basecognition.yaml
api:
  tokens:
    - {name: support-agent, role: agent, token: env:BC_AGENT_TOKEN}
    - {name: support-portal, role: intent_authority, token: env:BC_APP_TOKEN}
    - {name: admin, role: admin, token: env:BC_ADMIN_TOKEN, namespaces: ["*"]}
  # allow_unauthenticated_local: true   # loopback only, never admin
```

## Python SDK

```python
from basecognition import BaseCognition

bc = BaseCognition(config="./basecognition.yaml")  # acts as an intent authority
task = bc.register_task(
    "task_456",
    contract="stripe.refund_completed@1.0.0",
    intent={
        "payment_id": "pi_123",
        "request_id": "req_9",
        "requested_amount_minor": 10000,
        "currency": "usd",
        "requested_at": "2026-11-24T12:00:00Z",
    },
)
bc.ingest_event(
    task.id,
    {
        "event_id": "e1",
        "operation": "stripe.refund",
        "arguments": {"payment_id": "pi_123", "amount_minor": 5000},
    },
)
receipt = bc.verify(task.id)
print(receipt.status, [(c.check_id, c.verdict) for c in receipt.checks])

# one-shot, post-hoc scoped verification
bc.verify(contract="stripe.refund_completed@1.0.0", inputs={...}, context={"events": [...]})

# embedded in an executing agent: cannot assert intent
agent_bc = BaseCognition(config="./basecognition.yaml", role="agent")
```

`bc.register_task(task_id, intent="free text")` uses the optional model resolver if AI is enabled;
otherwise it raises "intent unresolved ... no model was called".

## TypeScript (`sdks/typescript`)

```ts
import { BaseCognitionClient } from "@basecognition/client";
const client = new BaseCognitionClient({ baseUrl: "http://127.0.0.1:8787", token: process.env.BC_APP_TOKEN });
await client.registerTask({ task_id: "t1", contract: "stripe.refund_completed@1.0.0", intent: {...} });
const receipt = await client.verify("t1");
```

```bash
cd sdks/typescript && npm ci && npm test
```

## CLI

`init`, `doctor`, `version`, `contracts list|show|validate|compile|approve|deactivate`,
`providers list`, `connections check`, `tasks register`, `events ingest`, `verify [--final]`,
`receipts show|export|replay|purge-evidence`, `worker run [--once]`, `serve`, `mcp`, `demo`.
Every listing command accepts `--json`.

## MCP server (`basecognition mcp --role agent`)

Stdio transport, logs on stderr. Tools: `register_task`, `ingest_event`, `verify_task`,
`get_receipt`, `list_contracts`, `get_contract`. Contract approval, secrets, connections and
commands are never exposed. The role is fixed by whoever launches the server (`agent` or
`intent_authority`, never `admin`).

```json
{"mcpServers": {"basecognition": {"command": "basecognition", "args": ["mcp", "--role", "agent"]}}}
```
