# Contract specification (schema v1)

A contract is a reusable, versioned definition of success, written in YAML or JSON and validated
strictly (unknown fields, duplicate keys, Python YAML tags and NaN are rejected). Examples:
`registry/` (25 application templates, composites, one example contract).

## Top level

| Field | Meaning |
|---|---|
| `schema_version: 1` | Contract schema version (independent of the package version) |
| `kind` | `contract` (default) or `composite` |
| `id`, `version` | `provider.snake_case` + semver. `id@version` with different content is a conflict |
| `claim_type` | `state_holds` (desired state, no causation), `state_transition` (changed during the task, via baseline or source history), `execution_correlated` (this task's action, via a trusted task key) |
| `inputs` | Typed inputs (below) |
| `evidence` | Evidence specs (below) |
| `assertions` | Checks (below) |
| `correlation` | `task_key` (input holding the trusted key), `not_before` (records created earlier are stale), `require_task_link` |
| `temporal` | `deadline_after`, `poll_interval`, `max_attempts`, `transient_at_deadline: inconclusive|fail` |
| `aliases` | Trusted operation identities resolving to this contract (exact match, no fuzzy) |
| `event_aliases` | Operations whose events may feed `from_event` inputs without resolving the contract |
| `limitations` | What the contract cannot establish (required by review) |

## Inputs

`type`: `string | integer | boolean | timestamp | string_list | integer_list | object`.
Money is **integer minor units**. Options: `required`, `minimum`, `maximum`, `pattern`, `enum`,
`max_length`, `origin` (`intent` default, `action`, `context`) and `from_event` (dotted path into
the latest matching tool event).

* `intent` inputs come from registered intent. Without authoritative intent they may be derived
  from a tool event, but are then labelled `tool_call_derived` and cannot drive intent checks.
* `action` inputs (what the agent attempted) only ever come from observed events; they cannot be
  registered as intent.

## Evidence specs

```yaml
- id: refund
  provider: stripe            # registered provider
  connection: payments_read   # configured connection (secret handle, allowlists)
  operation: find_refund_by_request
  parameters: {payment_id: {ref: inputs.payment_id}, flag: {value: true}}
  correlation: task_bound     # task_bound | resource_bound | none
  require_complete: false     # bounded search completeness required
  baseline: false             # captured at registration (before execution) as baseline.<id>
  max_age: 10m                # snapshot freshness
```

Bindings are `{ref: inputs.x}`, `{ref: task.task_id}`, `{ref: evidence.<earlier id>.<field>}`
(evidence chaining, e.g. checks for a PR's head SHA read from GitHub) or `{value: ...}`. There is
no string interpolation.

## Assertions

```yaml
- id: requested_amount_matches
  scope: intent               # action | intent | policy
  required: true
  requires: [refund]          # evidence prerequisites (expression references are added)
  expression: evidence.refund.amount_minor == inputs.requested_amount_minor
  transient_when: evidence.refund.status == "pending"   # PENDING before the deadline
  applies_if_inputs: [body_digest]   # required only when these optional inputs are supplied
  observe: ...                # display-only value for the receipt
  expect: ...
```

### Expression dialect `cel-subset/1`

CEL (cel-python 0.5.0) restricted to roots `inputs, evidence, baseline, policy, task, now`;
functions `size has timestamp duration int string bool` + extensions `sum_of distinct abs_diff
within count_where_eq missing_keys changed_keys`; methods `size startsWith endsWith contains all
exists exists_one map filter`. No regex, no clock, no I/O; size/depth limits. Floats are rejected
in evidence and inputs.

| Evaluation outcome | Verdict |
|---|---|
| true / false | PASS / FAIL |
| missing field, type error, non-boolean, eval error | UNKNOWN (never FAIL) |

## Verdict rules (per assertion, in order)

1. Scope not requested → NOT_ASSESSED (required) or evaluated informationally (optional).
2. Intent scope with non-assessable intent origin (tool-call-derived/unknown) → NOT_ASSESSED.
3. Missing input → PENDING if it is event-fed and not final, else UNKNOWN.
4. Evidence prerequisites: authoritative absence (complete search, not found) → PENDING, FAILED
   after the deadline (UNKNOWN if only the budget ran out); terminal error/uncorrelated/stale →
   UNKNOWN; retriable/incomplete → PENDING (UNKNOWN when final).
5. `transient_when` true → PENDING (at deadline: UNKNOWN, or FAIL with `transient_at_deadline: fail`).
6. Expression outcome (table above).

## Composites

```yaml
kind: composite
children:
  - {outcome_id: ticket, contract: zendesk.ticket_closed@1.0.0, required: true,
     inputs: {ticket_id: {ref: inputs.ticket_id}, accepted_statuses: {value: [solved, closed]}}}
```

Children are pinned (version + digest) at registration; each has its own deadline and baselines.
The parent status uses the same truth table over required children; all child statuses and checks
remain visible.

## Lifecycle

`draft → validated → approved → deprecated → revoked`. Bundled templates ship approved after
review and fixture validation; local and compiled contracts start as drafts. Only approved
versions run; revocation blocks new runs and leaves historical receipts untouched.
