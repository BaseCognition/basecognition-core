# Connector setup

**Status for every integration: implemented and fixture-tested only; none has been live-tested
against a real account.** Field mappings follow each provider's public API documentation as known
at implementation time. Re-verify them against the official documentation for your pinned API
version before production use. Run `basecognition connections check` after configuring.

| Integration | Provider id | Operations | Guide |
|---|---|---|---|
| Stripe | `stripe` | find_refund_by_request, list_refunds_for_request, get_payment_intent, get_subscription | [stripe.md](stripe.md) |
| GitHub | `github` | get_pull_request, get_commit, list_check_runs | [github.md](github.md) |
| PostgreSQL | `postgres` | get_record, record_exists, run_query, table_snapshot | [postgres.md](postgres.md) |
| Zendesk | `zendesk` | get_ticket, list_ticket_audits | [zendesk.md](zendesk.md) |
| Shopify | `shopify` | get_order, find_orders_by_task_key, list_fulfillments | [shopify.md](shopify.md) |
| Gmail | `gmail` | get_message, get_draft | [gmail.md](gmail.md) |
| Generic | `rest`, `mcp`, `browser`, `ci`, `events` | configured per connection | [generic.md](generic.md) |

Secrets are always `env:NAME` handles. Connections allowlist hosts and operations; anything else
is denied before any request is made.
