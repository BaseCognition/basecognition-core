# Trust model and threat controls

BaseCognition is a trust product. Untrusted by default: agent traces, tool arguments and results,
agent claims, external content, webhooks until signature-verified, candidate contracts, LLM
output, MCP tool annotations. No independent security audit has been performed.

| Threat / failure | Control (code) | Tests |
|---|---|---|
| Agent changes success criteria after execution | Immutable registered intent and pinned contract digests; action inputs never registrable as intent (`runtime/service.py`, `contracts/binding.py`) | `tests/unit/runtime/test_service.py` |
| Agent asserts original intent | Roles: only `intent_authority`/`admin` may register intent; REST tokens, MCP role fixed by operator (`security/roles.py`, `api/app.py`) | REST, MCP, SDK tests |
| Agent fabricates evidence | Evidence only from configured providers with their own credentials; tool results are lookup hints that must be corroborated (`evidence/collector.py`) | Stripe/GitHub hint tests |
| Old, duplicate or unrelated records match | Trusted task keys, `not_before` staleness, account identity checks, complete bounded searches, no equal-value matching (`engine/evaluator.py`, providers) | stale/wrong-identity contract cases |
| Malicious contract or model output | Strict schema, duplicate-key rejection, CEL subset with allowlists/limits, no eval; draft/validated/approved lifecycle; compiler never lets a model write CEL | `tests/unit/engine`, `tests/unit/compiler`, `tests/security` |
| SSRF / unsafe connector calls | Per-connection host allowlists, HTTPS only (HTTP only for explicitly private fixtures), DNS/IP checks, metadata/link-local blocked, no redirects, typed and escaped path params, traversal refused (`providers/generic/http.py`, `rest.py`) | `tests/security/test_security_regressions.py` |
| SQL injection / writes | `sql.Identifier` for allowlisted tables, approved parameterized templates (SELECT/WITH, single statement), `REPEATABLE READ READ ONLY`, `statement_timeout`, row budgets, identity check (`providers/integrations/postgres.py`) | `tests/integration/test_postgres_provider.py` |
| Arbitrary command execution | Command provider runs only admin-configured argv with `{python}`/`{report}` placeholders inside bubblewrap (no network, clean env, read-only system, protected tests override repo copies); refuses when no sandbox (`providers/generic/command.py`) | `tests/security/test_sandbox.py` |
| Browser side effects / credential theft | Fresh context per read, only allowlisted host and GET requests, locator extraction only, no injected script (`providers/generic/browser.py`) | `tests/integration/test_browser_provider.py` |
| Untrusted MCP tools | Pinned server identity, tool allowlist, optional input-schema digest, minimal environment (`providers/generic/mcp_client.py`) | `tests/integration/test_mcp_client.py` |
| Webhook forgery / replay | HMAC (timestamped + raw), tolerance window, constant-time compare, dedup by (source, event id), only authenticated events become evidence (`security/webhooks.py`) | REST + provider tests |
| Cross-account / namespace access | Namespaced principals; source account identity checks (Stripe account, Gmail mailbox, DB user@db) | namespace and identity tests |
| Secret exposure / PII | `env:NAME` handles only, redaction of errors/logs, secrets never persisted, minimized evidence (Gmail bodies → digest), no telemetry, no model calls unless enabled | `test_secret_values_never_stored`, NL redaction tests |
| Resource abuse | Body, expression, list, row, page, timeout, output and attempt limits | various |
| Partial / stale / unavailable evidence | Completeness, freshness and error typing; fail closed to PENDING/INCONCLUSIVE | evaluator + contract cases |
| Contract / API drift | Schema-mismatch errors, selector drift, MCP schema digests, pinned API versions, digest-pinned contracts | drift tests |
| Prompt injection | Model inputs treated as data, allowlisted contract choices, typed validation, no tools for models, compiler builds expressions itself | `tests/unit/intent`, `tests/unit/compiler` |

## Residual risks and limits

* Read-only credentials are enforced by the source system, not by BaseCognition. Some scopes are
  coarse (`gmail.readonly`, Zendesk agent tokens); users may decline them.
* `READ ONLY` transactions do not neutralize side-effecting database functions a role may call.
* Third-party code providers are trusted code, not sandboxed. Nothing is auto-installed.
* SQLite is not encrypted at rest; file mode is 0600. Hashes are integrity aids, not tamper-proof
  storage or anonymization.
* A UI shows what it displays; webhooks are best-effort; 404s are rarely authoritative.
* No compliance certification is claimed. Report vulnerabilities per `SECURITY.md`.
