"""Demo 1 runner: customer call resolution (Zendesk + Shopify fixtures, composite contract)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import (
    DATA_DIR,
    DemoResult,
    FixedClock,
    deterministic_ids,
    load_scenarios,
)
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.saas_api import ShopifyFixtureAPI, ZendeskFixtureAPI
from basecognition.models.common import parse_duration
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.storage.sqlite import SQLiteStore

COMPOSITE = "composite.customer_replacement_resolved@1.0.0"
CALL_CENTER = Principal(name="call-center-workflow", role=Role.INTENT_AUTHORITY)
VOICE_AGENT = Principal(name="voice-agent", role=Role.AGENT)


def scenario_names() -> list[str]:
    return list(load_scenarios("support")["scenarios"])


def transcript() -> str:
    return (DATA_DIR / "support_call_transcript.txt").read_text(encoding="utf-8")


def build(name: str, store_path: str = ":memory:") -> tuple[Any, FixedClock, dict[str, Any]]:
    data = load_scenarios("support")
    sc: dict[str, Any] = data["scenarios"][name]
    ticket = {**data["base"]["ticket"], **sc.get("ticket", {})}
    replacement = {**data["base"]["replacement"], **sc.get("replacement", {})}
    orders = [data["base"]["original"]] + ([] if sc.get("no_replacement") else [replacement])
    zendesk = ZendeskFixtureAPI({"tickets": [ticket], "failure": sc.get("zendesk_failure")})
    shopify = ShopifyFixtureAPI({"orders": orders})
    transports = FixtureTransports()
    transports.register("zendesk_demo", zendesk.transport)
    transports.register("shopify_demo", shopify.transport)
    connections = [
        ConnectionConfig(
            connection_id="support_read",
            provider_id="zendesk",
            base_url="https://acme.zendesk.com",
            allowed_hosts=["acme.zendesk.com"],
            allowed_operations=["get_ticket", "list_ticket_audits"],
            transport="fixture:zendesk_demo",
            account_identity="acme",
        ),
        ConnectionConfig(
            connection_id="shop_read",
            provider_id="shopify",
            base_url="https://acme.myshopify.com",
            allowed_hosts=["acme.myshopify.com"],
            allowed_operations=["get_order", "list_fulfillments", "find_orders_by_task_key"],
            transport="fixture:shopify_demo",
            account_identity="acme",
        ),
    ]
    start = datetime.fromisoformat(data["registered_at"].replace("Z", "+00:00"))
    clock = FixedClock(start)
    service = build_service(
        Config(store=store_path, connections=connections),
        store=SQLiteStore(store_path),
        transports=transports,
        clock=clock,
        id_factory=deterministic_ids(name[:12]),
    )
    return service, clock, {"data": data, "scenario": sc, "start": start}


def record_agent_events(service: Any, task_id: str, name: str, sc: dict[str, Any]) -> None:
    service.ingest_event(
        task_id,
        {
            "event_id": f"evt_{name}_order",
            "operation": "shopify.create_replacement_order",
            "arguments": {"original_order_id": "4001", "items": {"SKU-LAMP": 1}},
            "result_hint": {"order_id": "gid://shopify/Order/4002"},
            "claimed_status": "replacement created",
        },
        principal=VOICE_AGENT,
    )
    service.ingest_event(
        task_id,
        {
            "event_id": f"evt_{name}_ticket",
            "operation": "zendesk.solve_ticket",
            "arguments": {"ticket_id": "77"},
            "claimed_status": "ticket resolved",
        },
        principal=VOICE_AGENT,
    )


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    service, clock, ctx = build(name, store_path)
    data, sc, start = ctx["data"], ctx["scenario"], ctx["start"]
    task_id = f"task_support_{name}"
    if sc.get("ai_intent"):
        from basecognition.llm.adapter import FakeModelAdapter
        from basecognition.sdk.client import BaseCognition

        # Recorded model output for the transcript (offline). The model may only choose among
        # approved contracts and fill declared inputs; the result is labelled ai_extracted.
        service.model_adapter = FakeModelAdapter(
            {"intent": {"contract": COMPOSITE, "fields": dict(data["intent"])}}
        )
        BaseCognition(service=service, name="call-center-workflow").register_task(
            task_id,
            intent=transcript(),
            contract=COMPOSITE,
            policy_refs=["replacement_policy_free_v1"],
        )
        service.model_adapter = None  # verification itself never uses a model
    else:
        service.register_task(
            task_id=task_id,
            contract=COMPOSITE,
            intent=dict(data["intent"]),
            principal=CALL_CENTER,
            policy_refs=["replacement_policy_free_v1"],
            supplied_by="call-center case form (structured)",
        )
    clock.advance(timedelta(minutes=2))
    record_agent_events(service, task_id, name, sc)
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
