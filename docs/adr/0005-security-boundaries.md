# ADR 0005: Security boundaries and trust model

* Status: Accepted (2026-11-24)

## Decision
* **Untrusted by default:** agent traces, tool arguments/results, agent claims, external content,
  webhooks (until signature-verified), candidate contracts, LLM output, MCP tool annotations.
* **Roles:** `agent` (register task only if authorized as intent authority, ingest events, request
  verification, read receipts/contracts) vs `admin` (validate/compile/approve/revoke contracts,
  manage connections). Approval is never exposed to the agent role over REST or MCP.
* **Immutability:** registered intent, pinned contract versions and committed contract instances
  are append-only; corrections create linked revisions/runs. Terminal receipts are immutable.
* **Providers:** read-only operations declared in manifests; allowlisted hosts/operations; SSRF
  guards (DNS/IP checks, no link-local/metadata, private ranges only with explicit config,
  redirect re-validation); SQL only via approved parameterized templates in read-only
  transactions with timeouts and row limits; command execution only via allowlisted argv in an
  isolated runner and **disabled when isolation is unavailable**; browser only on allowlisted
  routes/selectors with a separate verifier session.
* **Secrets:** referenced by handle (`env:NAME` or local secrets file), never in contracts,
  evidence or logs; redaction applied to errors and logs.
* **Network:** REST binds to loopback by default; remote binding requires token auth.
* **No telemetry**, no model calls unless explicitly enabled.

## Consequences
Third-party code plugins are trusted code (not sandboxed) and require deliberate local
installation. Read-only credentials are a goal enforced by the source system, not a guarantee.
