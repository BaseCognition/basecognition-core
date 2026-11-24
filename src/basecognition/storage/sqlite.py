"""SQLite store: migrations, transactions, restrictive file permissions.

SQLite is not encrypted at rest. Credentials are never written to any table.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from basecognition.canonical import canonical_bytes, digest, format_timestamp
from basecognition.storage.migrations import MIGRATIONS


class StoreError(RuntimeError):
    pass


class ConflictError(StoreError):
    """An immutable record already exists with different content."""


class NotFoundError(StoreError):
    pass


def _ts(value: datetime | None) -> str | None:
    return format_timestamp(value) if value is not None else None


def _json(value: Any) -> str:
    return canonical_bytes(value).decode("utf-8")


class SQLiteStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            p = Path(self.path)
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                fd = os.open(p, os.O_CREAT | os.O_WRONLY, 0o600)
                os.close(fd)
            p.chmod(0o600)
        self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._lock = threading.RLock()
        self._depth = 0
        self.migrate()

    # ------------------------------------------------------------------ infra

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._conn
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._conn.execute("COMMIT")

    def migrate(self) -> int:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)"
            )
            applied = {r[0] for r in self._conn.execute("SELECT version FROM schema_migrations")}
            for version, sql in MIGRATIONS:
                if version in applied:
                    continue
                with self.transaction() as c:
                    for statement in _split_sql(sql):
                        c.execute(statement)
                    c.execute("INSERT INTO schema_migrations(version) VALUES (?)", (version,))
            return max(v for v, _ in MIGRATIONS)

    def schema_version(self) -> int:
        row = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0] or 0)

    def _one(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    # ------------------------------------------------------------------ tasks

    def insert_task(
        self, task_id: str, namespace: str, registered_at: datetime, context: dict[str, Any]
    ) -> bool:
        """Insert immutable task context. Returns False if an identical one already exists."""
        d = digest(context)
        with self.transaction() as c:
            row = c.execute(
                "SELECT context_digest FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is not None:
                if row[0] != d:
                    raise ConflictError(
                        f"task {task_id!r} already registered with different "
                        "content; registered intent is immutable"
                    )
                return False
            c.execute(
                "INSERT INTO tasks(task_id, namespace, registered_at, context_json, context_digest)"
                " VALUES (?,?,?,?,?)",
                (task_id, namespace, _ts(registered_at), _json(context), d),
            )
            return True

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT context_json FROM tasks WHERE task_id = ?", (task_id,))
        return json.loads(row[0]) if row else None

    def insert_event(
        self, task_id: str, source: str, event_id: str, received_at: datetime, event: dict[str, Any]
    ) -> bool:
        """Insert an event; duplicate (task, source, event_id) is ignored (returns False)."""
        d = digest({k: v for k, v in event.items() if k != "received_at"})
        with self.transaction() as c:
            row = c.execute(
                "SELECT event_digest FROM task_events WHERE task_id=? AND source=? AND event_id=?",
                (task_id, source, event_id),
            ).fetchone()
            if row is not None:
                return False
            c.execute(
                "INSERT INTO task_events(task_id, source, event_id, received_at, event_json,"
                " event_digest) VALUES (?,?,?,?,?,?)",
                (task_id, source, event_id, _ts(received_at), _json(event), d),
            )
            return True

    def list_events(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT event_json FROM task_events WHERE task_id=? ORDER BY received_at, event_id",
            (task_id,),
        )
        return [json.loads(r[0]) for r in rows]

    # ------------------------------------------------------------------ contracts

    def upsert_contract_version(
        self,
        contract_id: str,
        version: str,
        digest_: str,
        status: str,
        source: str,
        document: dict[str, Any],
        now: datetime,
    ) -> None:
        with self.transaction() as c:
            row = c.execute(
                "SELECT digest FROM contract_versions WHERE contract_id=? AND version=?",
                (contract_id, version),
            ).fetchone()
            if row is not None:
                if row[0] != digest_:
                    raise ConflictError(
                        f"{contract_id}@{version} already exists with a different digest"
                    )
                return
            c.execute(
                "INSERT INTO contract_versions(contract_id, version, digest, status, source,"
                " document_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    contract_id,
                    version,
                    digest_,
                    status,
                    source,
                    _json(document),
                    _ts(now),
                    _ts(now),
                ),
            )

    def set_contract_status(
        self, contract_id: str, version: str, status: str, actor: str, reason: str, now: datetime
    ) -> None:
        with self.transaction() as c:
            row = c.execute(
                "SELECT digest FROM contract_versions WHERE contract_id=? AND version=?",
                (contract_id, version),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"{contract_id}@{version} not found")
            c.execute(
                "UPDATE contract_versions SET status=?, updated_at=? WHERE contract_id=? AND"
                " version=?",
                (status, _ts(now), contract_id, version),
            )
            c.execute(
                "INSERT INTO contract_approvals(contract_id, version, digest, action, actor,"
                " reason, at) VALUES (?,?,?,?,?,?,?)",
                (contract_id, version, row[0], status, actor, reason, _ts(now)),
            )

    def list_contract_versions(self) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT contract_id, version, digest, status, source, document_json"
            " FROM contract_versions ORDER BY contract_id, version"
        )
        return [
            {
                "contract_id": r[0],
                "version": r[1],
                "digest": r[2],
                "status": r[3],
                "source": r[4],
                "document": json.loads(r[5]),
            }
            for r in rows
        ]

    def contract_audit(self, contract_id: str, version: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT action, actor, reason, at, digest FROM contract_approvals"
            " WHERE contract_id=? AND version=? ORDER BY id",
            (contract_id, version),
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ instances

    def insert_instance(self, instance: dict[str, Any]) -> None:
        with self.transaction() as c:
            exists = c.execute(
                "SELECT 1 FROM contract_instances WHERE instance_id=?", (instance["instance_id"],)
            ).fetchone()
            if exists:
                raise ConflictError("contract instances are immutable")
            c.execute(
                "INSERT INTO contract_instances(instance_id, task_id, outcome_id, contract_id,"
                " version, digest, instance_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    instance["instance_id"],
                    instance["task_id"],
                    instance["outcome_id"],
                    instance["contract_id"],
                    instance["contract_version"],
                    instance["contract_digest"],
                    _json(instance),
                    instance["created_at"],
                ),
            )

    def list_instances(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT instance_json FROM contract_instances WHERE task_id=? ORDER BY created_at,"
            " instance_id",
            (task_id,),
        )
        return [json.loads(r[0]) for r in rows]

    def get_instance(self, instance_id: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT instance_json FROM contract_instances WHERE instance_id=?", (instance_id,)
        )
        return json.loads(row[0]) if row else None

    # ------------------------------------------------------------------ runs

    def insert_run(
        self,
        run_id: str,
        task_id: str,
        namespace: str,
        deadline: datetime,
        dedup_key: str | None,
        now: datetime,
    ) -> str:
        """Create a run, or return the existing run id for the same dedup key."""
        with self.transaction() as c:
            if dedup_key is not None:
                row = c.execute(
                    "SELECT run_id FROM verification_runs WHERE dedup_key=?", (dedup_key,)
                ).fetchone()
                if row is not None:
                    return str(row[0])
            c.execute(
                "INSERT INTO verification_runs(run_id, task_id, namespace, state, attempt,"
                " next_attempt_at, deadline, dedup_key, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    task_id,
                    namespace,
                    "queued",
                    0,
                    _ts(now),
                    _ts(deadline),
                    dedup_key,
                    _ts(now),
                    _ts(now),
                ),
            )
            return run_id

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM verification_runs WHERE run_id=?", (run_id,))
        return dict(row) if row else None

    def runs_for_task(self, task_id: str) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self._all(
                "SELECT * FROM verification_runs WHERE task_id=? ORDER BY created_at", (task_id,)
            )
        ]

    def begin_attempt(self, run_id: str, now: datetime) -> int:
        with self.transaction() as c:
            row = c.execute(
                "SELECT attempt, state FROM verification_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(run_id)
            if row[1] in ("completed",):
                raise StoreError("run already completed; terminal receipts are immutable")
            attempt = int(row[0]) + 1
            c.execute(
                "UPDATE verification_runs SET attempt=?, state='running', updated_at=?"
                " WHERE run_id=?",
                (attempt, _ts(now), run_id),
            )
            c.execute(
                "INSERT INTO run_attempts(run_id, attempt, started_at) VALUES (?,?,?)",
                (run_id, attempt, _ts(now)),
            )
            return attempt

    def finish_attempt(
        self,
        run_id: str,
        attempt: int,
        status: str,
        now: datetime,
        *,
        final: bool,
        next_attempt_at: datetime | None,
        receipt_id: str | None,
        error: str | None = None,
    ) -> None:
        with self.transaction() as c:
            c.execute(
                "UPDATE run_attempts SET finished_at=?, status=?, error=? WHERE run_id=? AND"
                " attempt=?",
                (_ts(now), status, error, run_id, attempt),
            )
            state = "completed" if final else ("pending" if error is None else "error")
            c.execute(
                "UPDATE verification_runs SET state=?, next_attempt_at=?, latest_receipt_id ="
                " COALESCE(?, latest_receipt_id), updated_at=?, lease_until=NULL WHERE run_id=?",
                (state, _ts(next_attempt_at), receipt_id, _ts(now), run_id),
            )

    def due_runs(self, now: datetime, limit: int = 50) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self._all(
                "SELECT * FROM verification_runs"
                " WHERE state IN ('queued','pending','error','running')"
                " AND next_attempt_at IS NOT NULL AND next_attempt_at <= ?"
                " AND (lease_until IS NULL OR lease_until <= ?)"
                " ORDER BY next_attempt_at LIMIT ?",
                (_ts(now), _ts(now), limit),
            )
        ]

    def lease_run(self, run_id: str, now: datetime, until: datetime) -> bool:
        with self.transaction() as c:
            cur = c.execute(
                "UPDATE verification_runs SET lease_until=? WHERE run_id=? AND"
                " (lease_until IS NULL OR lease_until <= ?) AND state != 'completed'",
                (_ts(until), run_id, _ts(now)),
            )
            return cur.rowcount == 1

    def list_attempts(self, run_id: str) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self._all(
                "SELECT * FROM run_attempts WHERE run_id=? ORDER BY attempt", (run_id,)
            )
        ]

    # ------------------------------------------------------------------ evidence

    def insert_evidence(
        self,
        evidence_id: str,
        run_id: str,
        attempt: int,
        spec_id: str,
        instance_id: str,
        envelope: dict[str, Any],
        collected_at: datetime,
    ) -> str:
        d = digest(envelope)
        with self.transaction() as c:
            c.execute(
                "INSERT INTO evidence_snapshots(evidence_id, run_id, attempt, spec_id,"
                " instance_id, digest, envelope_json, collected_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    evidence_id,
                    run_id,
                    attempt,
                    spec_id,
                    instance_id,
                    d,
                    _json(envelope),
                    _ts(collected_at),
                ),
            )
        return d

    def evidence_for_attempt(self, run_id: str, attempt: int) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT evidence_id, spec_id, instance_id, digest, envelope_json, deleted_at"
            " FROM evidence_snapshots WHERE run_id=? AND attempt=? ORDER BY evidence_id",
            (run_id, attempt),
        )
        return [
            {
                "evidence_id": r[0],
                "spec_id": r[1],
                "instance_id": r[2],
                "digest": r[3],
                "envelope": json.loads(r[4]) if r[4] else None,
                "deleted": r[5] is not None,
            }
            for r in rows
        ]

    def delete_evidence_content(self, run_id: str, now: datetime) -> int:
        """Retention: drop evidence content but keep the digest row for audit."""
        with self.transaction() as c:
            cur = c.execute(
                "UPDATE evidence_snapshots SET envelope_json=NULL, deleted_at=? WHERE run_id=?"
                " AND deleted_at IS NULL",
                (_ts(now), run_id),
            )
            return cur.rowcount

    # ------------------------------------------------------------------ baselines

    def insert_baseline(
        self,
        task_id: str,
        spec_id: str,
        evidence_id: str,
        envelope: dict[str, Any],
        collected_at: datetime,
    ) -> str:
        d = digest(envelope)
        with self.transaction() as c:
            exists = c.execute(
                "SELECT 1 FROM task_baselines WHERE task_id=? AND spec_id=?", (task_id, spec_id)
            ).fetchone()
            if exists:
                raise ConflictError("baselines are immutable once captured")
            c.execute(
                "INSERT INTO task_baselines(task_id, spec_id, evidence_id, digest, envelope_json,"
                " collected_at) VALUES (?,?,?,?,?,?)",
                (task_id, spec_id, evidence_id, d, _json(envelope), _ts(collected_at)),
            )
        return d

    def baselines_for_task(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT spec_id, evidence_id, digest, envelope_json FROM task_baselines"
            " WHERE task_id=? ORDER BY spec_id",
            (task_id,),
        )
        return [
            {
                "spec_id": r[0],
                "evidence_id": r[1],
                "digest": r[2],
                "envelope": json.loads(r[3]) if r[3] else None,
            }
            for r in rows
        ]

    # ------------------------------------------------------------------ webhooks

    def insert_webhook_event(self, row: dict[str, Any]) -> bool:
        """Insert an authenticated event; replays of the same (source, event_id) are ignored."""
        with self.transaction() as c:
            exists = c.execute(
                "SELECT 1 FROM webhook_events WHERE source_id=? AND event_id=?",
                (row["source_id"], row["event_id"]),
            ).fetchone()
            if exists:
                return False
            c.execute(
                "INSERT INTO webhook_events(source_id, event_id, namespace, event_type,"
                " event_time, task_key, received_at, authenticated, fields_json, body_digest)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    row["source_id"],
                    row["event_id"],
                    row["namespace"],
                    row["event_type"],
                    row["event_time"],
                    row["task_key"],
                    row["received_at"],
                    1 if row["authenticated"] else 0,
                    _json(row["fields"]),
                    row["body_digest"],
                ),
            )
            return True

    def find_webhook_events(
        self, source_id: str, event_type: str, task_key: str | None, limit: int = 100
    ) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT event_id, event_type, event_time, task_key, received_at, authenticated,"
            " fields_json, namespace FROM webhook_events WHERE source_id=? AND event_type=?"
            " AND authenticated=1 AND (? IS NULL OR task_key=?)"
            " ORDER BY COALESCE(event_time, received_at), event_id LIMIT ?",
            (source_id, event_type, task_key, task_key, limit),
        )
        return [
            {
                "event_id": r[0],
                "event_type": r[1],
                "event_time": r[2],
                "task_key": r[3],
                "received_at": r[4],
                "authenticated": bool(r[5]),
                "fields": json.loads(r[6]),
                "namespace": r[7],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------ receipts

    def insert_receipt(self, receipt: dict[str, Any]) -> None:
        with self.transaction() as c:
            try:
                c.execute(
                    "INSERT INTO receipts(receipt_id, run_id, task_id, namespace, status, final,"
                    " attempt, receipt_json, semantic_digest, issued_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        receipt["receipt_id"],
                        receipt["run_id"],
                        receipt["task_id"],
                        receipt["namespace"],
                        receipt["status"],
                        1 if receipt["final"] else 0,
                        receipt["attempt"],
                        _json(receipt),
                        receipt["semantic_digest"],
                        receipt["issued_at"],
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"receipt rejected: {exc}") from exc

    def get_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT receipt_json FROM receipts WHERE receipt_id=?", (receipt_id,))
        return json.loads(row[0]) if row else None

    def receipts_for_task(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT receipt_json FROM receipts WHERE task_id=? ORDER BY issued_at, receipt_id",
            (task_id,),
        )
        return [json.loads(r[0]) for r in rows]


def _split_sql(script: str) -> list[str]:
    statements: list[str] = []
    for chunk in script.split(";"):
        lines = [ln for ln in chunk.splitlines() if not ln.strip().startswith("--")]
        stmt = "\n".join(lines).strip()
        if stmt:
            statements.append(stmt)
    return statements
