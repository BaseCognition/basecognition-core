"""REST API through the real service (FastAPI TestClient)."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from basecognition.api.app import create_app
from basecognition.config import ApiConfig, ApiToken
from basecognition.security.secrets import SecretResolver
from basecognition.security.webhooks import WebhookSource, sign
from tests.conftest import CONTRACT, INTENT, refund

TOKENS = {
    "BC_AGENT": "agent-token-0123456789",
    "BC_PORTAL": "portal-token-0123456789",
    "BC_ADMIN": "admin-token-0123456789",
    "BC_OTHER": "other-token-0123456789",
}
CFG = ApiConfig(
    tokens=[
        ApiToken(name="agent", role="agent", token="env:BC_AGENT"),
        ApiToken(name="portal", role="intent_authority", token="env:BC_PORTAL"),
        ApiToken(name="admin", role="admin", token="env:BC_ADMIN", namespaces=["*"]),
        ApiToken(
            name="other-team", role="intent_authority", token="env:BC_OTHER", namespaces=["other"]
        ),
    ]
)


def h(name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS['BC_' + name.upper()]}"}


@pytest.fixture
def api(harness):
    hx = harness([refund("re_1", 5000)])
    hx.service.collector.secrets = SecretResolver({"BC_WH": "whsecret"})
    hx.service.webhook_sources = {
        "payments": WebhookSource(source_id="payments", secret="env:BC_WH")
    }
    client = TestClient(
        create_app(hx.service, CFG, SecretResolver({**TOKENS, "BC_WH": "whsecret"}))
    )
    return hx, client


def register(client, who="portal", **over):
    body = {"task_id": "t1", "contract": CONTRACT, "intent": INTENT, **over}
    return client.post("/v1/tasks", json=body, headers=h(who))


def test_full_flow_mismatch(api) -> None:
    _, client = api
    assert register(client).status_code == 201
    r = client.post(
        "/v1/tasks/t1/events",
        headers=h("agent"),
        json={
            "event_id": "e1",
            "operation": "stripe.refund",
            "arguments": {"payment_id": "pi_t", "amount_minor": 5000},
        },
    )
    assert r.status_code == 201 and r.json()["inserted"]
    receipt = client.post("/v1/tasks/t1/verify", headers=h("agent"), json={}).json()
    assert receipt["status"] == "FAILED"  # verdict in body; HTTP 200
    got = client.get(f"/v1/receipts/{receipt['receipt_id']}", headers=h("agent"))
    assert got.status_code == 200 and got.json()["semantic_digest"] == receipt["semantic_digest"]
    rp = client.post(f"/v1/receipts/{receipt['receipt_id']}/replay", headers=h("agent")).json()
    assert rp["matches"] is True
    run = client.get(f"/v1/runs/{receipt['run_id']}", headers=h("agent")).json()
    assert run["state"] == "completed"


def test_async_verify_returns_202(api) -> None:
    _, client = api
    register(client)
    r = client.post("/v1/tasks/t1/verify", headers=h("agent"), json={"wait": False})
    assert r.status_code == 202 and r.json()["status"] == "accepted"


def test_auth_required_and_roles_enforced(api) -> None:
    _, client = api
    assert client.post("/v1/tasks", json={"task_id": "x", "contract": CONTRACT}).status_code == 401
    assert client.get("/v1/contracts", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert register(client, who="agent").status_code == 403  # agents cannot assert intent
    ok = client.post("/v1/tasks", headers=h("agent"), json={"task_id": "t2", "contract": CONTRACT})
    assert ok.status_code == 201  # post-hoc registration without intent is allowed


def test_admin_endpoints_never_available_to_agents(api) -> None:
    _, client = api
    url = "/v1/contracts/stripe.refund_completed/1.0.0/approve"
    assert client.post(url, headers=h("agent")).status_code == 403
    assert client.post(url, headers=h("portal")).status_code == 403
    doc = {"document": "schema_version: 1\nid: a.b\n", "format": "yaml"}
    assert client.post("/v1/contracts/validate", headers=h("agent"), json=doc).status_code == 403
    v = client.post("/v1/contracts/validate", headers=h("admin"), json=doc)
    assert v.status_code == 200 and v.json()["valid"] is False


def test_namespace_isolation(api) -> None:
    _, client = api
    register(client)
    assert client.post("/v1/tasks/t1/verify", headers=h("other"), json={}).status_code == 403
    r = client.post(
        "/v1/tasks",
        headers=h("other"),
        json={"task_id": "t9", "contract": CONTRACT, "namespace": "default"},
    )
    assert r.status_code == 403


def test_immutable_intent_conflict_and_validation_errors(api) -> None:
    _, client = api
    register(client)
    r = register(client, intent={**INTENT, "requested_amount_minor": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    bad = client.post("/v1/tasks", headers=h("portal"), json={"task_id": "t3", "nope": 1})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"
    unsup = register(client, task_id="t4", contract="nope.contract@1.0.0")
    assert unsup.status_code == 422 and unsup.json()["error"]["code"] == "unsupported"


def test_payload_limit(api) -> None:
    _, client = api
    big = {"task_id": "t1", "contract": CONTRACT, "intent": {"x": "a" * 2_000_000}}
    assert client.post("/v1/tasks", headers=h("portal"), json=big).status_code == 413


def test_unknown_resources_404(api) -> None:
    _, client = api
    assert client.get("/v1/receipts/vr_nope", headers=h("agent")).status_code == 404
    assert client.get("/v1/contracts/x.y/1.0.0", headers=h("agent")).status_code == 404


def test_webhook_signature_required(api) -> None:
    hx, client = api
    body = json.dumps(
        {"id": "evt_1", "type": "refund.succeeded", "created_at": "2026-11-24T12:00:00Z"}
    ).encode()
    ts = int(hx.clock().timestamp())
    ok = client.post(
        "/v1/webhooks/payments",
        content=body,
        headers={"x-signature": sign("whsecret", body, timestamp=ts)},
    )
    assert ok.status_code == 202 and ok.json()["inserted"]
    dup = client.post(
        "/v1/webhooks/payments",
        content=body,
        headers={"x-signature": sign("whsecret", body, timestamp=ts)},
    )
    assert dup.json()["inserted"] is False
    bad = client.post("/v1/webhooks/payments", content=body, headers={"x-signature": "t=1,v1=x"})
    assert bad.status_code == 401
    hx.clock.advance(timedelta(hours=1))


def test_unauthenticated_local_mode_never_admin(harness) -> None:
    hx = harness()
    cfg = ApiConfig(allow_unauthenticated_local=True, unauthenticated_role="intent_authority")
    client = TestClient(create_app(hx.service, cfg, SecretResolver({})))
    assert (
        client.post(
            "/v1/tasks", json={"task_id": "t1", "contract": CONTRACT, "intent": INTENT}
        ).status_code
        == 201
    )
    assert client.post("/v1/contracts/stripe.refund_completed/1.0.0/approve").status_code == 403


def test_health(api) -> None:
    _, client = api
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json()["status"] == "ready"
