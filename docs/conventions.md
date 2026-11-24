# Conventions

* **Schema versions** (`schema_version` in contracts, receipts, tasks) are integers versioned
  independently of the package version. Breaking changes bump the integer.
* **IDs**: contracts `provider.snake_case_outcome` + semver (`stripe.refund_completed@1.0.0`).
  Generated IDs are prefixed: `task_`, `run_`, `vr_` (receipt), `ev_` (evidence), `ci_` (instance), `att_`.
* **Money**: integer minor units + ISO 4217 lowercase currency. No floats.
* **Time**: timezone-aware UTC everywhere; serialized RFC 3339 with `Z`.
* **Statuses**: uppercase enums (`PASS`, `FAIL`, `PENDING`, `UNKNOWN`, `NOT_ASSESSED`;
  `VERIFIED`, `FAILED`, `PENDING`, `INCONCLUSIVE`, `UNSUPPORTED`).
* **Reason codes**: lowercase snake_case (`missing_evidence`, `type_error`, `correlation_unestablished`).
* **REST**: `/v1/...`, JSON, error envelope `{"error": {"code", "message", "details"}}`.
* **CLI exit codes**: 0 verified/ok, 1 failed, 2 usage/config error, 3 pending, 4 inconclusive, 5 unsupported.
* **Fixtures**: deterministic, seeded, fixed timestamps; all demo output labelled "fixture".
