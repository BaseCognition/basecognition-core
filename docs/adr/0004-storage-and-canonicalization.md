# ADR 0004: Local storage and canonical serialization

* Status: Accepted (2026-11-24)

## Decision
* SQLite (stdlib `sqlite3`) is the default store with numbered SQL migrations, `foreign_keys=ON`,
  WAL mode, explicit transactions, and file mode 0600. A repository interface allows a PostgreSQL
  store later. SQLite is **not encrypted at rest**; this is documented.
* Tables: tasks, task_events, contract_versions, contract_approvals, contract_instances,
  connections_metadata, evidence_snapshots, verification_runs, run_attempts, receipts.
  Credentials are never stored in any table.
* Canonical JSON: UTF-8, keys sorted, no insignificant whitespace, integers only for money,
  NaN/Infinity rejected, timestamps normalized to RFC 3339 UTC with `Z` and microsecond precision
  trimmed, Decimal serialized as string. Digests are `sha256:<hex>` of canonical bytes.
* Hashes are integrity aids for comparison against a trusted reference. They are not proof of
  truth or tamper-proof storage, and hashes of low-entropy PII are not anonymization.

## Consequences
Single-node only; fine for local/dev and modest workloads, not an enterprise throughput claim.
