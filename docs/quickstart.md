# Quickstart (offline, no credentials)

Prerequisites: Linux or macOS, Python 3.12+, [uv](https://docs.astral.sh/uv/). Optional: PostgreSQL
server binaries (migration/offboarding demos), Chromium (offboarding demo; Playwright-compatible
build or `BASECOGNITION_BROWSER_EXECUTABLE`), bubblewrap (sandboxed PR scenarios), Node 20+
(TypeScript client).

```bash
git clone <this repository> && cd basecognition-core
uv sync --all-extras
uv run basecognition demo refund --scenario partial_amount_mismatch
```

Expected (abridged): the customer asked for $100, the agent refunded $50, the processor said
"succeeded":

```
STATUS  FAILED   [FAILED]
  action  VERIFIED      All 3 required action checks passed.
  intent  FAILED        Failed: requested_amount_matches.
  [FAIL] intent requested_amount_matches: condition_not_met  expected=10000 observed=5000
Limitations:
  - Fixture evidence; not a live system.
```

The exit code is 1 (FAILED). The passing variant:

```bash
uv run basecognition demo refund --scenario correct_full_refund   # exit 0, VERIFIED
```

All demos (fixture systems only; nothing live is touched):

```bash
uv run basecognition demo refund
uv run basecognition demo support
uv run basecognition demo pr
uv run basecognition demo migration
uv run basecognition demo offboarding
uv run basecognition demo compiler
```

## Your own task

```bash
uv run basecognition init                      # writes basecognition.yaml (never overwrites)
uv run basecognition contracts list
uv run basecognition tasks register task_1 --contract stripe.refund_completed@1.0.0 \
  --intent '{"payment_id":"pi_123","request_id":"req_9","requested_amount_minor":10000,"currency":"usd","requested_at":"2026-11-24T12:00:00Z"}'
uv run basecognition events ingest task_1 --event '{"event_id":"e1","operation":"stripe.refund","arguments":{"payment_id":"pi_123","amount_minor":10000}}'
uv run basecognition verify task_1
```

Register intent **before** the agent acts, from the system that owns the user's request (an
*intent authority*). Agent tool events are untrusted context: they supply attempted values and
lookup hints, never the original intent. Without a configured connection the verdict is
INCONCLUSIVE, by design.

Exit codes: 0 verified, 1 failed, 2 usage/config error, 3 pending, 4 inconclusive, 5 unsupported.

## Cleanup

The demos use in-memory stores and temporary databases. `basecognition init` creates
`basecognition.yaml` and, on first use, `.basecognition/basecognition.db`; delete them to reset.
