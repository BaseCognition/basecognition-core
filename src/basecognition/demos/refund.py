"""Demo 3 runner: refund / financial action (fixture-backed, offline)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import DemoResult, FixedClock, deterministic_ids, load_scenarios
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.stripe_api import StripeFixtureAPI
from basecognition.models.common import Scope, parse_duration
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.storage.sqlite import SQLiteStore

CONTRACT = "stripe.refund_completed@1.0.0"
ACCOUNT = "acct_fixture_demo"
AGENT = Principal(name="support-agent", role=Role.AGENT)
PORTAL = Principal(name="support-portal", role=Role.INTENT_AUTHORITY)


def scenario_names() -> list[str]:
    return list(load_scenarios("refund")["scenarios"])


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    data = load_scenarios("refund")
    sc: dict[str, Any] = data["scenarios"][name]
    start = datetime.fromisoformat(data["registered_at"].replace("Z", "+00:00"))
    clock = FixedClock(start)
    created_base = int(start.timestamp())
    refunds = []
    for r in sc.get("refunds", []):
        raw: dict[str, Any] = {
            "id": r["id"],
            "object": "refund",
            "amount": r["amount"],
            "currency": "usd",
            "status": r["status"],
            "created": created_base + int(r["created_offset"]),
            "payment_intent": data["intent"]["payment_id"],
            "charge": "ch_demo_001",
            "metadata": {"request_id": r["request_id"]} if r.get("request_id") else {},
        }
        refunds.append(raw)
    api = StripeFixtureAPI(
        {"account": ACCOUNT, "refunds": refunds, "page_size": 1, "failure": sc.get("failure")}
    )
    transports = FixtureTransports()
    transports.register("stripe_demo", api.transport)
    config = Config(
        store=store_path,
        connections=[
            ConnectionConfig(
                connection_id="payments_read",
                provider_id="stripe",
                base_url="https://api.stripe.com",
                account_identity=ACCOUNT,
                allowed_operations=["find_refund_by_request", "list_refunds_for_request"],
                allowed_hosts=["api.stripe.com"],
                transport="fixture:stripe_demo",
            )
        ],
    )
    service = build_service(
        config,
        store=SQLiteStore(store_path),
        transports=transports,
        clock=clock,
        id_factory=deterministic_ids(name[:12]),
    )
    task_id = f"task_refund_{name}"
    policy_refs = sc.get("policy_refs")
    scopes = [Scope.ACTION, Scope.INTENT] + ([Scope.POLICY] if policy_refs else [])
    if sc.get("no_intent"):
        service.register_task(task_id=task_id, contract=CONTRACT, principal=AGENT, scopes=scopes)
    else:
        service.register_task(
            task_id=task_id,
            contract=CONTRACT,
            intent=dict(data["intent"]),
            principal=PORTAL,
            scopes=scopes,
            policy_refs=policy_refs,
        )
    ev = sc["event"]
    clock.advance(timedelta(seconds=90))
    service.ingest_event(
        task_id,
        {
            "event_id": f"evt_{name}",
            "operation": "stripe.refund",
            "arguments": {
                "payment_id": data["intent"]["payment_id"],
                "amount_minor": ev["amount_minor"],
            },
            "result_hint": {"refund_id": ev["refund_id"]},
            "claimed_status": "success",
        },
        principal=AGENT,
    )
    if "evaluate_after" in sc:
        clock.now = start + parse_duration(sc["evaluate_after"])
    else:
        clock.advance(timedelta(seconds=30))
    receipt = service.verify(task_id, force_final=bool(sc.get("force_final")))
    return DemoResult(
        scenario=name,
        expected=sc["expected"],
        actual=receipt.status.value,
        receipt_text=render_text(receipt),
        receipt_json=receipt.model_dump(mode="json"),
    )
