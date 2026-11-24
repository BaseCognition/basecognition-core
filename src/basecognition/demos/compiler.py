"""Compiler demo: unfamiliar purchase-order API -> draft -> validation -> approval -> runtime.

The fake model replays recorded proposals (offline). After approval, verification runs with AI
disabled through the generic REST provider against a local fixture API.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx

from basecognition.app import build_service
from basecognition.compiler.compiler import CompileRequest
from basecognition.compiler.service import compile_and_register
from basecognition.config import Config
from basecognition.contracts.loader import parse_document
from basecognition.demos.common import DATA_DIR, DemoResult, FixedClock, deterministic_ids
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.llm.adapter import FakeModelAdapter
from basecognition.models.common import ContractStatus
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.storage.sqlite import SQLiteStore

ADMIN = Principal(name="procurement-admin", role=Role.ADMIN, namespaces=frozenset({"*"}))
OWNER = Principal(name="procurement-workflow", role=Role.INTENT_AUTHORITY)
AGENT = Principal(name="procurement-agent", role=Role.AGENT)
SCENARIOS: dict[str, dict[str, Any]] = {
    "generated_contract_verifies": {"expected": "VERIFIED", "proposal": "good", "total": 125000},
    "generated_contract_catches_wrong_total": {
        "expected": "FAILED",
        "proposal": "good",
        "total": 99000,
    },
    "write_operation_rejected": {
        "expected": "REJECTED",
        "proposal": "good",
        "operation_id": "approvePurchaseOrder",
    },
    "injected_docs_proposal_rejected": {"expected": "REJECTED", "proposal": "injected"},
    "weakened_rule_rejected": {"expected": "REJECTED", "proposal": "weakened"},
}


def scenario_names() -> list[str]:
    return list(SCENARIOS)


def _load(name: str) -> dict[str, Any]:
    return parse_document((DATA_DIR / "compiler" / name).read_text(encoding="utf-8"))


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    sc = SCENARIOS[name]
    openapi = _load("purchase_orders.openapi.yaml")
    request_doc = _load("compile_request.yaml")
    proposals = _load("model_proposals.yaml")
    total = sc.get("total", 125000)

    def po_api(request: httpx.Request) -> httpx.Response:
        if request.method != "GET" or request.url.path != "/v1/purchase-orders/po_77":
            return httpx.Response(404, json={})
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": "po_77",
                    "status": "approved",
                    "supplier": {"id": "sup_9", "name": "Bolt"},
                    "totals": {"amount_minor": total, "currency": "eur"},
                    "created_at": "2026-11-24T12:00:30Z",
                    "metadata": {"request_id": "req-po-7"},
                }
            },
        )

    transports = FixtureTransports()
    transports.register("po_demo", lambda: httpx.MockTransport(po_api))
    clock = FixedClock(datetime.fromisoformat("2026-11-24T12:00:00+00:00"))
    fake = FakeModelAdapter({"compile": proposals[sc["proposal"]]})
    service = build_service(
        Config(store=store_path),
        store=SQLiteStore(store_path),
        transports=transports,
        clock=clock,
        model_adapter=fake,
        id_factory=deterministic_ids(name[:12]),
    )
    req = CompileRequest.model_validate(
        {
            **request_doc,
            "openapi": openapi,
            "operation_id": sc.get("operation_id", request_doc["operation_id"]),
        }
    )
    report = compile_and_register(service, req, principal=ADMIN)
    lines = [
        f"[FIXTURE] compiler demo / {name}",
        f"  method={report.method} model={report.model_id} stage={report.stage} ok={report.ok}",
        f"  faults caught: {sum(f.caught for f in report.faults)}/{len(report.faults)}",
        *[f"  error: {e}" for e in report.errors],
        *[f"  unsupported: {u}" for u in report.unsupported_requirements],
    ]
    if not report.ok or report.contract is None:
        return DemoResult(
            scenario=name,
            expected=sc["expected"],
            actual="REJECTED",
            receipt_text="\n".join(lines),
            receipt_json=report.to_dict(),
        )
    ref = f"{report.contract['id']}@{report.contract['version']}"
    # Explicit, audited human approval; then run with AI disabled.
    service.transition_contract(
        ref, ContractStatus.APPROVED, principal=ADMIN, reason="reviewed generated draft and report"
    )
    service.model_adapter = None
    op_cfg = report.connection_operation or {}
    service.collector.connections = {
        "procurement_read": ConnectionConfig(
            connection_id="procurement_read",
            provider_id="rest",
            base_url="https://procurement.example.test",
            allowed_hosts=["procurement.example.test"],
            allowed_operations=list(op_cfg),
            transport="fixture:po_demo",
            options={"operations": op_cfg},
        )
    }
    task_id = f"task_po_{name}"
    service.register_task(
        task_id=task_id,
        contract=ref,
        principal=OWNER,
        intent={
            "po_id": "po_77",
            "supplier_id": "sup_9",
            "expected_total_minor": 125000,
            "currency": "eur",
            "task_key": "req-po-7",
            "requested_at": "2026-11-24T12:00:00Z",
        },
    )
    clock.advance(timedelta(minutes=1))
    service.ingest_event(
        task_id,
        {"event_id": "e1", "operation": "procurement.raise_po", "arguments": {"supplier": "sup_9"}},
        principal=AGENT,
    )
    receipt = service.verify(task_id)
    text = "\n".join(lines) + "\n\n" + render_text(receipt)
    return DemoResult(
        scenario=name,
        expected=sc["expected"],
        actual=receipt.status.value,
        receipt_text=text,
        receipt_json=receipt.model_dump(mode="json"),
    )
