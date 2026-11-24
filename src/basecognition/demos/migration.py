"""Demo 5 runner: data migration reconciliation against local disposable PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import DemoResult, FixedClock, deterministic_ids, load_scenarios
from basecognition.demos.pg import demo_postgres_dsn, with_dbname
from basecognition.evidence.provider import ConnectionConfig
from basecognition.models.common import Scope
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore

CONTRACT = "postgres.migration_reconciled@1.0.0"
PIPELINE = Principal(name="data-platform", role=Role.INTENT_AUTHORITY)
AGENT = Principal(name="migration-agent", role=Role.AGENT)
SNAPSHOT = {
    "relation": "public.customers",
    "key": "id",
    "columns": ["id", "email", "balance_minor"],
    "watermark_column": "updated_at",
    "required_non_null": ["email"],
    "sum_columns": ["balance_minor"],
}


def scenario_names() -> list[str]:
    return list(load_scenarios("migration")["scenarios"])


def _seed(dsn: str, dbname: str, rows: list[list[Any]], unique: bool) -> None:
    import psycopg
    from psycopg import sql

    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(dbname)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
    with psycopg.connect(with_dbname(dsn, dbname), autocommit=True) as conn:
        pk = "PRIMARY KEY" if unique else ""
        conn.execute(
            f"CREATE TABLE customers (id integer {pk}, email text, "
            "balance_minor bigint, updated_at timestamptz NOT NULL)"
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO customers (id, email, balance_minor, updated_at) "
                "VALUES (%s, %s, %s, %s)",
                rows,
            )


def _target_rows(source: list[list[Any]], spec: Any) -> list[list[Any]]:
    rows = [list(r) for r in source]
    if spec == "copy":
        return rows
    drop = set(spec.get("drop_ids", []))
    rows = [r for r in rows if r[0] not in drop]
    for rid, changes in (spec.get("change") or {}).items():
        for r in rows:
            if r[0] == int(rid):
                if "email" in changes:
                    r[1] = changes["email"]
                if "balance_minor" in changes:
                    r[2] = changes["balance_minor"]
    for rid in spec.get("duplicate_ids", []):
        rows.extend([list(r) for r in rows if r[0] == rid][:1])
    return rows


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    data = load_scenarios("migration")
    sc: dict[str, Any] = data["scenarios"][name]
    base_dsn = demo_postgres_dsn()
    source_rows = [list(r) for r in data["source_rows"]]
    src_db, tgt_db = f"bc_demo_src_{name}", f"bc_demo_tgt_{name}"
    _seed(base_dsn, src_db, source_rows, unique=True)
    if sc["target"] != "unreachable":
        _seed(base_dsn, tgt_db, _target_rows(source_rows, sc["target"]), unique=False)
    tgt_dsn = (
        with_dbname(base_dsn, tgt_db)
        if sc["target"] != "unreachable"
        else "host=/nonexistent/bc-demo port=1 user=bc dbname=none connect_timeout=1"
    )
    secrets = SecretResolver(
        {"BC_DEMO_SRC_DSN": with_dbname(base_dsn, src_db), "BC_DEMO_TGT_DSN": tgt_dsn}
    )
    options = {"snapshots": {"customers": SNAPSHOT}, "fixture": True, "connect_timeout_s": 2}
    config = Config(
        store=store_path,
        connections=[
            ConnectionConfig(
                connection_id="migration_source",
                provider_id="postgres",
                secret="env:BC_DEMO_SRC_DSN",
                allowed_operations=["table_snapshot"],
                options=options,
            ),
            ConnectionConfig(
                connection_id="migration_target",
                provider_id="postgres",
                secret="env:BC_DEMO_TGT_DSN",
                allowed_operations=["table_snapshot"],
                options=options,
            ),
        ],
    )
    start = datetime.fromisoformat(data["registered_at"].replace("Z", "+00:00"))
    clock = FixedClock(start)
    service = build_service(
        config,
        store=SQLiteStore(store_path),
        secrets=secrets,
        clock=clock,
        id_factory=deterministic_ids(name[:12]),
    )
    intent: dict[str, Any] = {"source_snapshot": "customers", "target_snapshot": "customers"}
    if not sc.get("omit_watermark"):
        intent["watermark"] = data["watermark"]
    task_id = f"task_migration_{name}"
    service.register_task(
        task_id=task_id, contract=CONTRACT, intent=intent, principal=PIPELINE, scopes=[Scope.INTENT]
    )
    clock.advance(timedelta(minutes=10))
    service.ingest_event(
        task_id,
        {
            "event_id": f"evt_{name}",
            "operation": "postgres.migrate_table",
            "arguments": {"table": "customers"},
            "claimed_status": "migration complete",
        },
        principal=AGENT,
    )
    clock.advance(timedelta(seconds=30))
    receipt = service.verify(task_id, force_final=bool(sc.get("force_final")))
    return DemoResult(
        scenario=name,
        expected=sc["expected"],
        actual=receipt.status.value,
        receipt_text=render_text(receipt),
        receipt_json=receipt.model_dump(mode="json"),
    )
