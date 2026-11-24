"""Generic contract fixture runner: real registry, providers, collector, evaluator, receipts.

Each ``cases/<contract>.yaml`` declares a base fixture dataset per source, the registered
intent, an optional agent event, and named cases that patch the dataset and state the expected
receipt status. Only external systems are fixtures; nothing in the verification path is mocked.
"""

from __future__ import annotations

import copy
import itertools
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import FixedClock, deterministic_ids
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.github_api import GitHubFixtureAPI
from basecognition.fixtures.saas_api import GmailFixtureAPI, ShopifyFixtureAPI, ZendeskFixtureAPI
from basecognition.fixtures.stripe_api import StripeFixtureAPI
from basecognition.models.common import Scope, parse_duration
from basecognition.models.receipt import VerificationReceipt
from basecognition.security.roles import Principal, Role
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore

CASES_DIR = Path(__file__).parent / "cases"
T0 = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
OWNER = Principal(name="owner", role=Role.INTENT_AUTHORITY)
AGENT = Principal(name="agent", role=Role.AGENT)
_SEQ = itertools.count()
_TS_KEYS = {"created", "canceled_at", "cancel_at", "ended_at", "current_period_end"}
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T")


def load_suites() -> list[tuple[str, dict[str, Any]]]:
    return [(p.stem, yaml.safe_load(p.read_text())) for p in sorted(CASES_DIR.glob("*.yaml"))]


def _epochs(obj: Any, *, ms_keys: set[str] | None = None) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, str) and _ISO.match(v) and (k in _TS_KEYS or k in (ms_keys or ())):
                ts = datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
                out[k] = int(ts * 1000) if k in (ms_keys or ()) else int(ts)
            else:
                out[k] = _epochs(v, ms_keys=ms_keys)
        return out
    if isinstance(obj, list):
        return [_epochs(v, ms_keys=ms_keys) for v in obj]
    return obj


def _patch(data: dict[str, Any], patches: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(data)
    for path, value in (patches or {}).items():
        parts = path.split(".")
        target: Any = data
        for part in parts[:-1]:
            target = target[int(part)] if isinstance(target, list) else target.setdefault(part, {})
        last = parts[-1]
        if isinstance(target, list):
            target[int(last)] = value
        elif value == "__delete__":
            target.pop(last, None)
        else:
            target[last] = value
    return data


def run_case(
    suite: dict[str, Any], case: dict[str, Any], tmp: Path, pg_dsn: str | None = None
) -> VerificationReceipt:
    fixtures = _patch(suite.get("fixtures", {}), case.get("patch", {}))
    transports = FixtureTransports()
    stripe = StripeFixtureAPI({"account": "acct_test", **_epochs(fixtures.get("stripe", {}))})
    github = GitHubFixtureAPI(fixtures.get("github", {}))
    zendesk = ZendeskFixtureAPI(fixtures.get("zendesk", {}))
    shopify = ShopifyFixtureAPI(fixtures.get("shopify", {}))
    gmail = GmailFixtureAPI(_epochs(fixtures.get("gmail", {}), ms_keys={"internal_date_ms"}))
    for name, api in (
        ("stripe", stripe),
        ("github", github),
        ("zendesk", zendesk),
        ("shopify", shopify),
        ("gmail", gmail),
    ):
        transports.register(name, api.transport)
    artifacts = tmp / f"artifacts{next(_SEQ)}"
    for sha, xml in (fixtures.get("ci", {}).get("reports") or {}).items():
        (artifacts / sha).mkdir(parents=True, exist_ok=True)
        (artifacts / sha / "regression.xml").write_text(xml)

    def http(
        cid: str, provider: str, host: str, ops: list[str], account: str | None = None
    ) -> ConnectionConfig:
        return ConnectionConfig(
            connection_id=cid,
            provider_id=provider,
            base_url=f"https://{host}",
            allowed_hosts=[host],
            allowed_operations=ops,
            transport=f"fixture:{provider}",
            account_identity=account,
        )

    connections = [
        http(
            "payments_read",
            "stripe",
            "api.stripe.com",
            [
                "find_refund_by_request",
                "list_refunds_for_request",
                "get_payment_intent",
                "get_subscription",
            ],
            "acct_test",
        ),
        http(
            "github_read",
            "github",
            "api.github.com",
            ["get_pull_request", "get_commit", "list_check_runs"],
        ),
        http("support_read", "zendesk", "acme.zendesk.com", ["get_ticket", "list_ticket_audits"]),
        http(
            "shop_read",
            "shopify",
            "acme.myshopify.com",
            ["get_order", "list_fulfillments", "find_orders_by_task_key"],
        ),
        http(
            "mail_read",
            "gmail",
            "gmail.googleapis.com",
            ["get_message", "get_draft"],
            "agent@example.test",
        ),
        ConnectionConfig(
            connection_id="ci_artifacts",
            provider_id="ci",
            allowed_operations=["read_test_report"],
            options={
                "artifact_root": str(artifacts),
                "fixture": True,
                "suites": {
                    "regression": {
                        "required_tests": fixtures.get("ci", {}).get("required_tests", [])
                    }
                },
            },
        ),
    ]
    secrets: dict[str, str] = {}
    if "postgres" in fixtures and pg_dsn is not None:
        pg = fixtures["postgres"]
        secrets["BC_CASE_DSN"] = (
            "host=/nonexistent port=1 user=x dbname=x connect_timeout=1"
            if pg.get("unreachable")
            else pg_dsn
        )
        for cid in ("app_db_read", "migration_source", "migration_target"):
            connections.append(
                ConnectionConfig(
                    connection_id=cid,
                    provider_id="postgres",
                    secret="env:BC_CASE_DSN",
                    allowed_operations=[
                        "get_record",
                        "record_exists",
                        "run_query",
                        "table_snapshot",
                    ],
                    options={
                        "fixture": True,
                        **pg.get("options", {}).get(cid, pg.get("options", {}).get("default", {})),
                    },
                )
            )
    clock = FixedClock(T0)
    db = str(tmp / f"case{next(_SEQ)}.db")
    svc = build_service(
        Config(store=db, connections=connections),
        store=SQLiteStore(db),
        transports=transports,
        clock=clock,
        secrets=SecretResolver(secrets),
        id_factory=deterministic_ids(f"c{next(_SEQ)}"),
    )
    intent = _patch(suite.get("intent", {}), case.get("intent_patch", {}))
    scopes = [Scope(s) for s in case.get("scopes", suite.get("scopes", []))] or None
    task_id = "task_case"
    if case.get("no_intent"):
        svc.register_task(
            task_id=task_id, contract=suite["contract"], principal=AGENT, scopes=scopes
        )
    else:
        svc.register_task(
            task_id=task_id,
            contract=suite["contract"],
            intent=intent,
            principal=OWNER,
            scopes=scopes,
            policy_refs=case.get("policy_refs"),
        )
    for hook in case.get("after_register", []):
        if hook.get("sql") and pg_dsn:
            import psycopg

            with psycopg.connect(pg_dsn, autocommit=True) as c:
                c.execute(hook["sql"])
        for path, value in (hook.get("patch") or {}).items():
            src, *rest = path.split(".")
            api_obj = {"gmail": gmail, "zendesk": zendesk, "shopify": shopify}[src]
            target: Any = api_obj.messages if src == "gmail" else None
            if target is not None:
                target[rest[0]][rest[1]] = value
    clock.advance(timedelta(minutes=1))
    event = _patch(suite.get("event") or {}, case.get("event_patch", {}))
    if event and not case.get("no_event"):
        svc.ingest_event(task_id, {"event_id": "evt_case", **event}, principal=AGENT)
    clock.now = T0 + parse_duration(case.get("evaluate_after", "2m"))
    return svc.verify(task_id, force_final=bool(case.get("final")))
