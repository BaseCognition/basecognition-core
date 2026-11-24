"""PostgreSQL provider against a real, disposable local PostgreSQL server."""

from datetime import timedelta

import psycopg
import pytest

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import FixedClock, deterministic_ids
from basecognition.demos.pg import with_dbname
from basecognition.evidence.provider import ConnectionConfig
from basecognition.models.common import OutcomeStatus, Scope
from basecognition.providers.integrations.postgres import QueryTemplate, validate_template
from basecognition.security.roles import Principal, Role
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore
from tests.conftest import T0

pytestmark = pytest.mark.postgres
AUTH = Principal(name="app", role=Role.INTENT_AUTHORITY)
_n = iter(range(10_000))


@pytest.fixture
def db(pg_cluster):
    name = f"bc_t_{next(_n)}"
    with psycopg.connect(pg_cluster.dsn, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    dsn = with_dbname(pg_cluster.dsn, name)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            "CREATE TABLE orders (id text PRIMARY KEY, status text, amount_minor bigint,"
            " request_id text, created_at timestamptz)"
        )
        c.execute("CREATE TABLE audit (id serial, note text)")
    return dsn


def options(**over):
    base = {
        "tables": {
            "orders": {
                "relation": "public.orders",
                "key": "id",
                "columns": ["id", "status", "amount_minor"],
                "task_key_column": "request_id",
                "time_column": "created_at",
                "authoritative_absence": True,
            }
        },
        "queries": {
            "open_orders": {
                "sql": "SELECT count(*)::int AS n FROM orders WHERE status = %(status)s",
                "params": {"status": "string"},
            }
        },
        "fixture": True,
    }
    base.update(over)
    return base


def service(tmp_path, dsn, clock, **conn):
    cfg = Config(
        store=str(tmp_path / f"s{next(_n)}.db"),
        connections=[
            ConnectionConfig(
                connection_id="app_db_read",
                provider_id="postgres",
                secret="env:BC_T_DSN",
                allowed_operations=["get_record", "record_exists", "run_query"],
                options=conn.pop("options", options()),
                **conn,
            )
        ],
    )
    return build_service(
        cfg,
        store=SQLiteStore(cfg.store),
        clock=clock,
        secrets=SecretResolver({"BC_T_DSN": dsn}),
        id_factory=deterministic_ids(f"p{next(_n)}"),
    )


def insert(dsn, *rows):
    with psycopg.connect(dsn, autocommit=True) as c, c.cursor() as cur:
        cur.executemany("INSERT INTO orders VALUES (%s,%s,%s,%s,%s)", rows)


def created_task(svc, **intent_over):
    intent = {
        "table": "orders",
        "key": "o1",
        "request_id": "req_1",
        "expected_fields": {"status": "open", "amount_minor": 500},
        "requested_at": "2026-11-24T12:00:00Z",
        **intent_over,
    }
    svc.register_task(
        task_id="t1", contract="postgres.record_created@1.0.0", intent=intent, principal=AUTH
    )
    return svc.verify("t1")


def test_record_created_verified(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0 + timedelta(seconds=5)))
    r = created_task(service(tmp_path, db, FixedClock(T0 + timedelta(minutes=1))))
    assert r.status is OutcomeStatus.VERIFIED, r.checks


def test_record_with_wrong_values_fails(tmp_path, db) -> None:
    insert(db, ("o1", "open", 400, "req_1", T0 + timedelta(seconds=5)))
    r = created_task(service(tmp_path, db, FixedClock(T0 + timedelta(minutes=1))))
    assert r.status is OutcomeStatus.FAILED


def test_record_from_other_task_is_not_correlated(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_other", T0 + timedelta(seconds=5)))
    r = created_task(service(tmp_path, db, FixedClock(T0 + timedelta(minutes=1))))
    assert r.status is OutcomeStatus.INCONCLUSIVE
    assert "correlation_unestablished" in r.outcomes[0].reason_codes


def test_preexisting_record_is_stale(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0 - timedelta(days=3)))
    r = created_task(service(tmp_path, db, FixedClock(T0 + timedelta(minutes=1))))
    assert "stale_record" in r.outcomes[0].reason_codes


def test_absent_record_pending_then_failed_after_deadline(tmp_path, db) -> None:
    clock = FixedClock(T0 + timedelta(minutes=1))
    svc = service(tmp_path, db, clock)
    assert created_task(svc).status is OutcomeStatus.PENDING
    clock.advance(timedelta(hours=2))
    assert svc.verify("t1").status is OutcomeStatus.FAILED


def test_non_authoritative_absence_never_fails(tmp_path, db) -> None:
    opts = options()
    opts["tables"]["orders"]["authoritative_absence"] = False
    clock = FixedClock(T0 + timedelta(minutes=1))
    svc = service(tmp_path, db, clock, options=opts)
    created_task(svc)
    clock.advance(timedelta(hours=2))
    assert svc.verify("t1").status is OutcomeStatus.INCONCLUSIVE


def test_record_updated_uses_baseline(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0))
    clock = FixedClock(T0)
    svc = service(tmp_path, db, clock)
    svc.register_task(
        task_id="u1",
        contract="postgres.record_updated@1.0.0",
        intent={"table": "orders", "key": "o1", "expected_fields": {"status": "closed"}},
        principal=AUTH,
    )
    with psycopg.connect(db, autocommit=True) as c:
        c.execute("UPDATE orders SET status='closed' WHERE id='o1'")
    clock.advance(timedelta(minutes=1))
    r = svc.verify("u1")
    assert r.status is OutcomeStatus.VERIFIED
    assert any(e.spec_id == "baseline:before" for e in r.evidence)
    assert svc.replay(r.receipt_id).matches


def test_record_updated_without_change_fails_action(tmp_path, db) -> None:
    insert(db, ("o1", "closed", 500, "req_1", T0))
    clock = FixedClock(T0)
    svc = service(tmp_path, db, clock)
    svc.register_task(
        task_id="u1",
        contract="postgres.record_updated@1.0.0",
        intent={"table": "orders", "key": "o1", "expected_fields": {"status": "closed"}},
        principal=AUTH,
    )
    clock.advance(timedelta(minutes=1))
    r = svc.verify("u1")
    scopes = {s.scope: s.status for s in r.outcomes[0].scopes}
    assert scopes[Scope.INTENT] is OutcomeStatus.VERIFIED  # state holds
    assert scopes[Scope.ACTION] is OutcomeStatus.FAILED  # but nothing changed
    assert r.status is OutcomeStatus.FAILED


def test_record_absent(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0))
    clock = FixedClock(T0)
    svc = service(tmp_path, db, clock)
    svc.register_task(
        task_id="d1",
        contract="postgres.record_absent@1.0.0",
        intent={"table": "orders", "key": "o1"},
        principal=AUTH,
    )
    clock.advance(timedelta(minutes=1))
    assert svc.verify("d1").status is OutcomeStatus.PENDING
    with psycopg.connect(db, autocommit=True) as c:
        c.execute("DELETE FROM orders WHERE id='o1'")
    r = svc.verify("d1")
    assert r.status is OutcomeStatus.VERIFIED
    opt = next(c for c in r.checks if c.check_id == "existed_at_baseline")
    assert opt.verdict.value == "PASS"


def test_query_assertion(tmp_path, db) -> None:
    insert(db, ("o1", "open", 1, "r", T0), ("o2", "open", 1, "r", T0), ("o3", "x", 1, "r", T0))
    svc = service(tmp_path, db, FixedClock(T0))
    svc.register_task(
        task_id="q1",
        contract="postgres.query_assertion_passed@1.0.0",
        intent={"template": "open_orders", "params": {"status": "open"}, "expected_scalar": 2},
        principal=AUTH,
    )
    assert svc.verify("q1").status is OutcomeStatus.VERIFIED


# ------------------------------------------------------------------ security


def test_sql_injection_in_values_is_data(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0 + timedelta(seconds=5)))
    svc = service(tmp_path, db, FixedClock(T0 + timedelta(minutes=1)))
    created_task(svc, key="o1'; DROP TABLE orders; --")
    with psycopg.connect(db) as c:
        assert c.execute("SELECT count(*) FROM orders").fetchone()[0] == 1


def test_non_allowlisted_table_denied(tmp_path, db) -> None:
    svc = service(tmp_path, db, FixedClock(T0))
    r = created_task(svc, table="pg_shadow")
    assert any("policy_denied" in (e.error or "") for e in r.evidence)


def test_write_through_template_blocked_by_read_only_txn(tmp_path, db) -> None:
    opts = options(
        queries={
            "sneaky": {
                "sql": "WITH d AS (DELETE FROM orders RETURNING 1) SELECT count(*)::int FROM d",
                "params": {},
            }
        }
    )
    insert(db, ("o1", "open", 1, "r", T0))
    svc = service(tmp_path, db, FixedClock(T0), options=opts)
    svc.register_task(
        task_id="q1",
        contract="postgres.query_assertion_passed@1.0.0",
        intent={"template": "sneaky", "expected_scalar": 1},
        principal=AUTH,
    )
    r = svc.verify("q1", force_final=True)
    assert r.status is OutcomeStatus.INCONCLUSIVE
    assert any("policy_denied" in (e.error or "") for e in r.evidence)
    with psycopg.connect(db) as c:
        assert c.execute("SELECT count(*) FROM orders").fetchone()[0] == 1


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "SELECT 1; DROP TABLE orders",
        "SELECT * FROM orders WHERE id = '%s'",
        "SELECT %(a)s",
    ],
)
def test_template_validation(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_template("t", QueryTemplate(sql=sql, params={}))


def test_identity_mismatch_rejected(tmp_path, db) -> None:
    insert(db, ("o1", "open", 500, "req_1", T0 + timedelta(seconds=5)))
    svc = service(
        tmp_path, db, FixedClock(T0 + timedelta(minutes=1)), account_identity="someone@else"
    )
    r = created_task(svc)
    assert r.status is OutcomeStatus.INCONCLUSIVE
    assert any("forbidden" in (e.error or "") for e in r.evidence)


def test_statement_timeout(tmp_path, db) -> None:
    opts = options(
        statement_timeout_ms=100,
        queries={"slow": {"sql": "SELECT count(*)::int FROM pg_sleep(2)", "params": {}}},
    )
    svc = service(tmp_path, db, FixedClock(T0), options=opts)
    svc.register_task(
        task_id="q1",
        contract="postgres.query_assertion_passed@1.0.0",
        intent={"template": "slow", "expected_scalar": 1},
        principal=AUTH,
    )
    r = svc.verify("q1")
    assert r.status is OutcomeStatus.PENDING  # timeouts are retriable
    assert any("timeout" in (e.error or "") for e in r.evidence)
