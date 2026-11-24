"""Demo 2 runner: enterprise offboarding (mock portal via Playwright + PostgreSQL grants)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import DemoResult, FixedClock, deterministic_ids, load_scenarios
from basecognition.demos.pg import DemoUnavailable, demo_postgres_dsn, with_dbname
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures.portal import MockPortal
from basecognition.providers.generic.browser import chromium_available
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore

COMPOSITE = "composite.employee_offboarded@1.0.0"
HR = Principal(name="hr-offboarding-workflow", role=Role.INTENT_AUTHORITY)
AGENT = Principal(name="it-ops-agent", role=Role.AGENT)
ROUTES = {
    "employee_access": {
        "path": "/employees/{employee_id}",
        "params": {"employee_id": "string"},
        "wait_for": "#employee",
        "fields": {
            "employee_id": {"selector": "#employee", "attr": "data-employee-id"},
            "account_status": {"selector": "#account-status"},
        },
        "lists": {
            "apps": {
                "selector": "tr.app",
                "fields": {"app": {"attr": "data-app"}, "access": {"selector": "td.access"}},
            }
        },
    }
}
GRANTS_QUERY = {
    "active_grants_for_employee": {
        "sql": "SELECT count(*)::int AS n FROM access_grants WHERE employee_id = %(employee_id)s "
        "AND active",
        "params": {"employee_id": "string"},
    }
}


def scenario_names() -> list[str]:
    return list(load_scenarios("offboarding")["scenarios"])


def _seed(base_dsn: str, db: str, employee: str, systems: list[str], active: list[str]) -> str:
    import psycopg
    from psycopg import sql

    with psycopg.connect(base_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
    dsn = with_dbname(base_dsn, db)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE TABLE access_grants (employee_id text, system text, active bool)")
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO access_grants VALUES (%s, %s, %s)",
                [(employee, s, True) for s in systems],
            )
    return dsn


def _deactivate(dsn: str, employee: str, keep_active: list[str]) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            "UPDATE access_grants SET active = (system = ANY(%s)) WHERE employee_id = %s",
            (keep_active, employee),
        )


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    if not chromium_available():
        raise DemoUnavailable("no Chromium found; set BASECOGNITION_BROWSER_EXECUTABLE")
    data = load_scenarios("offboarding")
    sc: dict[str, Any] = data["scenarios"][name]
    emp = data["employee"]
    before = sc.get("before", data["before"])
    db_dsn = _seed(
        demo_postgres_dsn(), f"bc_demo_offb_{name}", emp["id"], data["required_systems"], []
    )
    portal_data: dict[str, Any] = {
        "employees": {emp["id"]: {**emp, "status": before["status"], "apps": dict(before["apps"])}},
        "drift": bool(sc.get("drift")),
        "down": bool(sc.get("down")),
    }
    with MockPortal(portal_data) as portal:
        connections = [
            ConnectionConfig(
                connection_id="portal_read",
                provider_id="browser",
                base_url=portal.base_url,
                allowed_hosts=["127.0.0.1"],
                allow_private_network=True,
                account_identity="verifier-readonly",
                allowed_operations=["employee_access"],
                options={"routes": ROUTES, "fixture": True},
            ),
            ConnectionConfig(
                connection_id="app_db_read",
                provider_id="postgres",
                secret="env:BC_DEMO_GRANTS_DSN",
                allowed_operations=["run_query"],
                options={"queries": GRANTS_QUERY, "fixture": True},
            ),
        ]
        start = datetime.fromisoformat(data["registered_at"].replace("Z", "+00:00"))
        clock = FixedClock(start)
        service = build_service(
            Config(store=store_path, connections=connections),
            store=SQLiteStore(store_path),
            clock=clock,
            secrets=SecretResolver({"BC_DEMO_GRANTS_DSN": db_dsn}),
            id_factory=deterministic_ids(name[:12]),
        )
        task_id = f"task_offboarding_{name}"
        # Registration captures the portal baseline before the agent acts.
        portal_data["down"] = False
        portal_data["drift"] = False
        service.register_task(
            task_id=task_id,
            contract=COMPOSITE,
            principal=HR,
            intent={
                "employee_id": emp["id"],
                "required_systems": data["required_systems"],
                "db_params": {"employee_id": emp["id"]},
            },
        )
        portal_data["drift"] = bool(sc.get("drift"))
        portal_data["down"] = bool(sc.get("down"))
        # The (external) agent acts; the fixture systems change state.
        after = sc["after"]
        portal_data["employees"][emp["id"]].update(
            {"status": after["status"], "apps": dict(after["apps"])}
        )
        _deactivate(db_dsn, emp["id"], sc.get("db_active", []))
        clock.advance(timedelta(minutes=3))
        service.ingest_event(
            task_id,
            {
                "event_id": f"evt_{name}",
                "operation": "iam.offboard",
                "arguments": {"employee_id": emp["id"]},
                "claimed_status": "all access revoked",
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
