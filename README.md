# BaseCognition Core

Check what AI agents did against the systems they changed.

An agent says "Done, your refund is on its way." The payment tool returned success. Did the
refund actually happen, for the amount the customer asked for? BaseCognition Core answers that
from the source system's own record, never from the agent or the tool's reply.

This package has two parts:

* **Checks:** rules, the comparisons, promise checks and receipts. Deterministic, no model.
* **SDK:** runs inside your agent's process. It records each tool call, reads the source
  system with your own read functions right after the write, rechecks while the record is
  missing, and sends the evidence to BaseCognition.

## The comparisons

| Comparison | Question |
|---|---|
| Intent vs execution | Did the agent attempt what was asked? |
| Intent vs outcome | Does the record show what was asked? |
| Execution vs outcome | Does the record show what the agent did? |
| Claim vs outcome | Was what the agent said true? |

Plus policy checks, a tenant check (the record must belong to the right account), and promise
checks for things the agent said it would do without calling a tool.

## Install

```bash
uv add basecognition
```

## SDK

```python
import basecognition as bc

bc.init(os.environ["BC_API_KEY"], agent="front-desk")


@bc.verifier("refund_payment")
async def get_refund(args, result):
    refund = await payments.get_refund(result["refund_id"])  # the payment API, live
    return {"amount": refund.amount, "property_id": refund.account_id} if refund else None


@bc.action("refund_payment", verify=True)  # adds "verified": True or "pending"
async def refund_payment(reservation_id: str, amount: int):
    return await payments.refund(reservation_id, amount)


with bc.context(session_id=call_id, tenant=hotel_id):
    await refund_payment("48190", 12000)

bc.transcript(call_id, turns, tenant=hotel_id)  # when the conversation ends
```

Rules:

* A verifier must read the source system's API. Never read your own database or cache.
* A verifier returns the record with a `property_id`, so a record from the wrong account is
  never confirmed.
* Nothing in the SDK blocks or changes your tool's result, except the `verified` field when you
  ask for it. If BaseCognition is unreachable, events are written to a local spool file and
  sent later.
* Card numbers, emails and phone numbers are removed before anything is sent.

## Checks

```python
from basecognition import Action, Read, Rule, evaluate

rule = Rule(
    id="refund",
    tool="refund_payment",
    execution="action.args.amount == asked.amount",
    outcome="record.amount == asked.amount",
    applied="record.amount == action.args.amount",
)

verdict = evaluate(
    rule,
    Action(tool="refund_payment", args={"amount": 12000}),
    Read(record=None),
    asked={"amount": 12000},
    said_done=True,
)
verdict.status  # failed
verdict.reasons  # ["record_not_found", "said_done_not_done"]
```

Checks are [CEL](https://cel.dev) expressions over `asked`, `action`, `record` and `tenant`.
Amounts are integers in minor units.

## Development

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

License: Apache-2.0.
