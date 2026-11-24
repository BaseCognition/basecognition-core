# PostgreSQL

* **Driver:** psycopg 3. Every read runs in `REPEATABLE READ READ ONLY` with `statement_timeout`
  and a row budget. The connection's `account_identity` is checked against `user@database`.
* **Credential:** a dedicated role with `SELECT` on the configured relations only. The DSN lives
  in an env handle.
* **Operations:** `get_record`/`record_exists` on allowlisted tables (identifiers via
  `sql.Identifier`), `run_query` on approved parameterized templates (single SELECT/WITH,
  `%(name)s` placeholders only), `table_snapshot` for keyed reconciliation at a watermark.

```yaml
connections:
  - connection_id: app_db_read
    provider_id: postgres
    secret: env:APP_DB_READONLY_DSN
    account_identity: verifier@appdb
    allowed_operations: [get_record, record_exists, run_query]
    options:
      tables:
        orders: {relation: public.orders, key: id, columns: [id, status, amount_minor],
                 task_key_column: request_id, time_column: created_at,
                 authoritative_absence: true}   # only if the role sees every row (no RLS)
      queries:
        active_grants_for_employee:
          sql: "SELECT count(*)::int AS n FROM access_grants WHERE employee_id = %(employee_id)s AND active"
          params: {employee_id: string}
      statement_timeout_ms: 5000
```

For migrations, configure `migration_source` and `migration_target` connections with
`snapshots` (`relation`, `key`, `columns`, `watermark_column`, `required_non_null`,
`sum_columns`). Without a watermark the result is inconclusive.

**Limitations:** read-only transactions do not block side-effecting functions your role may call.
Equality covers only the declared columns at the watermark. Snapshots are separate transactions.
