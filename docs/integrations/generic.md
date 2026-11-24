# Generic connectors

| Type | Provider | Configuration | Boundary |
|---|---|---|---|
| REST / OpenAPI | `rest` | `options.operations.<name>`: `path`, typed `params`, `query`, `record_path`/`list_path`, `fields`, `task_key_field`, `time_field`, `absence`, `pagination` | GET only; typed and escaped path params; host allowlist; no redirects |
| SQL | `postgres` | tables / approved templates / snapshots (see postgres.md) | read-only transactions, identifiers never interpolated |
| Browser | `browser` | `options.routes.<name>`: `path`, `params`, `wait_for`, `fields`, `lists`; `executable_path` | fresh context, allowlisted host + GET only, locator extraction only; drift → inconclusive |
| Command / CI | `ci` | `artifact_root`, `suites.<name>.required_tests`; for local runs `repo_mirror`, `tests_dir`, `argv` with `{python}`/`{report}` | bubblewrap sandbox required for `run_protected_suite`; otherwise refused |
| MCP | `mcp` | `server` (absolute `command`, `args`, `expected_name`), `tools.<name>` (`params`, `schema_digest`, `task_key_field`) | pinned identity, tool allowlist, minimal env |
| Webhooks | `events` | `webhook_sources` in config (`secret`, `scheme`, `signature_header`, paths, `fields`); connection `options.sources` | signature + tolerance + dedup; evidence only from authenticated events; never authoritative absence |

```yaml
webhook_sources:
  - {source_id: payments, secret: env:PAYMENTS_WEBHOOK_SECRET, scheme: timestamped,
     signature_header: stripe-signature, event_time_path: created,
     task_key_path: data.object.metadata.request_id, fields: {refund_id: data.object.id}}
```
