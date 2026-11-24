"""Numbered, append-only SQLite migrations. Never edit a released migration; add a new one."""

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE tasks (
            task_id TEXT PRIMARY KEY,
            namespace TEXT NOT NULL,
            registered_at TEXT NOT NULL,
            context_json TEXT NOT NULL,
            context_digest TEXT NOT NULL
        );
        CREATE INDEX idx_tasks_namespace ON tasks(namespace);

        CREATE TABLE task_events (
            task_id TEXT NOT NULL REFERENCES tasks(task_id),
            source TEXT NOT NULL,
            event_id TEXT NOT NULL,
            received_at TEXT NOT NULL,
            event_json TEXT NOT NULL,
            event_digest TEXT NOT NULL,
            PRIMARY KEY (task_id, source, event_id)
        );

        CREATE TABLE contract_versions (
            contract_id TEXT NOT NULL,
            version TEXT NOT NULL,
            digest TEXT NOT NULL,
            status TEXT NOT NULL,
            source TEXT NOT NULL,
            document_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (contract_id, version)
        );

        CREATE TABLE contract_approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_id TEXT NOT NULL,
            version TEXT NOT NULL,
            digest TEXT NOT NULL,
            action TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            at TEXT NOT NULL,
            FOREIGN KEY (contract_id, version) REFERENCES contract_versions(contract_id, version)
        );

        CREATE TABLE contract_instances (
            instance_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(task_id),
            outcome_id TEXT NOT NULL,
            contract_id TEXT NOT NULL,
            version TEXT NOT NULL,
            digest TEXT NOT NULL,
            instance_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_instances_task ON contract_instances(task_id);

        CREATE TABLE connections_metadata (
            connection_id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            config_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE verification_runs (
            run_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(task_id),
            namespace TEXT NOT NULL,
            state TEXT NOT NULL,
            attempt INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT,
            deadline TEXT NOT NULL,
            dedup_key TEXT UNIQUE,
            latest_receipt_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            lease_until TEXT
        );
        CREATE INDEX idx_runs_due ON verification_runs(state, next_attempt_at);

        CREATE TABLE run_attempts (
            run_id TEXT NOT NULL REFERENCES verification_runs(run_id),
            attempt INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT,
            error TEXT,
            PRIMARY KEY (run_id, attempt)
        );

        CREATE TABLE evidence_snapshots (
            evidence_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES verification_runs(run_id),
            attempt INTEGER NOT NULL,
            spec_id TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            envelope_json TEXT,
            collected_at TEXT NOT NULL,
            deleted_at TEXT
        );
        CREATE INDEX idx_evidence_run ON evidence_snapshots(run_id, attempt);

        CREATE TABLE receipts (
            receipt_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES verification_runs(run_id),
            task_id TEXT NOT NULL REFERENCES tasks(task_id),
            namespace TEXT NOT NULL,
            status TEXT NOT NULL,
            final INTEGER NOT NULL,
            attempt INTEGER NOT NULL,
            receipt_json TEXT NOT NULL,
            semantic_digest TEXT NOT NULL,
            issued_at TEXT NOT NULL
        );
        CREATE INDEX idx_receipts_task ON receipts(task_id);
        -- At most one terminal receipt per run: terminal receipts are immutable.
        CREATE UNIQUE INDEX idx_receipts_final ON receipts(run_id) WHERE final = 1;
        """,
    ),
    (
        2,
        """
        CREATE TABLE task_baselines (
            task_id TEXT NOT NULL REFERENCES tasks(task_id),
            spec_id TEXT NOT NULL,
            evidence_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            envelope_json TEXT,
            collected_at TEXT NOT NULL,
            PRIMARY KEY (task_id, spec_id)
        );
        """,
    ),
    (
        3,
        """
        CREATE TABLE webhook_events (
            source_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            namespace TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_time TEXT,
            task_key TEXT,
            received_at TEXT NOT NULL,
            authenticated INTEGER NOT NULL,
            fields_json TEXT NOT NULL,
            body_digest TEXT NOT NULL,
            PRIMARY KEY (source_id, event_id)
        );
        CREATE INDEX idx_webhook_lookup ON webhook_events(source_id, event_type, task_key);
        """,
    ),
]
