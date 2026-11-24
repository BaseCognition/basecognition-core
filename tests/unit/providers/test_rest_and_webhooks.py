import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from basecognition.evidence.provider import CollectionContext, ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import EvidenceRequest
from basecognition.providers.generic.events import EventsProvider
from basecognition.providers.generic.rest import RestProvider
from basecognition.security.secrets import SecretResolver
from basecognition.security.webhooks import WebhookRejected, WebhookSource, sign
from basecognition.storage.sqlite import SQLiteStore

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
POS = {
    f"po_{i}": {
        "id": f"po_{i}",
        "state": "approved",
        "totals": {"amount_minor": 100 * i},
        "meta": {"request_id": "req_1" if i == 1 else None},
        "created_at": "2026-11-24T12:05:00Z",
    }
    for i in range(1, 6)
}


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.startswith("/v1/pos/"):
        po = POS.get(path.rsplit("/", 1)[1])
        return httpx.Response(200, json={"data": po}) if po else httpx.Response(404, json={})
    if path == "/v1/pos":
        items = sorted(POS.values(), key=lambda p: p["id"])
        after = request.url.params.get("after")
        if after:
            items = [p for p in items if p["id"] > after]
        return httpx.Response(200, json={"items": items[:2], "more": len(items) > 2})
    return httpx.Response(404, json={})


OPTIONS = {
    "operations": {
        "get_po": {
            "path": "/v1/pos/{po_id}",
            "params": {"po_id": "string"},
            "record_path": "data",
            "fields": {
                "id": "id",
                "status": "state",
                "total_minor": "totals.amount_minor",
                "created_at": "created_at",
            },
            "id_field": "id",
            "time_field": "created_at",
            "task_key_field": "meta.request_id",
        },
        "get_po_strict": {
            "path": "/v1/pos/{po_id}",
            "params": {"po_id": "string"},
            "record_path": "data",
            "fields": {"id": "id"},
            "absence": "authoritative",
        },
        "list_pos": {
            "path": "/v1/pos",
            "list_path": "items",
            "fields": {"id": "id"},
            "pagination": {"style": "cursor", "cursor_param": "after", "has_more_path": "more"},
        },
    }
}


def rest(op: str, params: dict, task_key: str | None = "req_1", **conn):
    transports = FixtureTransports()
    transports.register("po", lambda: httpx.MockTransport(handler))
    c = ConnectionConfig(
        connection_id="po_api",
        provider_id="rest",
        base_url="https://po.example.test",
        allowed_hosts=["po.example.test"],
        allowed_operations=[op],
        transport="fixture:po",
        options=conn.pop("options", OPTIONS),
    )
    ctx = CollectionContext(
        task_id="t",
        namespace="default",
        run_id="r",
        attempt=1,
        spec_id="s",
        evidence_id="ev",
        now=NOW,
        deadline=NOW,
        connection=c,
        secrets=SecretResolver({}),
        transports=transports,
    )
    req = EvidenceRequest(
        provider_id="rest",
        connection_id="po_api",
        operation_id=op,
        typed_parameters=params,
        task_key=task_key,
    )
    return asyncio.run(RestProvider().collect(req, ctx))


def test_rest_record_mapping_and_correlation() -> None:
    env = rest("get_po", {"po_id": "po_1"})
    assert env.data == {
        "id": "po_1",
        "status": "approved",
        "total_minor": 100,
        "created_at": "2026-11-24T12:05:00Z",
    }
    assert env.correlation.status is CorrelationStatus.TASK_BOUND
    assert rest("get_po", {"po_id": "po_2"}).correlation.status is (CorrelationStatus.UNESTABLISHED)


def test_rest_path_params_are_typed_and_escaped() -> None:
    assert rest("get_po", {"po_id": 5}).error.code is EvidenceErrorCode.INVALID_REQUEST
    env = rest("get_po", {"po_id": "../../admin"})
    assert env.error.code is EvidenceErrorCode.INVALID_REQUEST  # traversal refused pre-request
    assert rest("get_po", {"po_id": "a/b"}).error.code is EvidenceErrorCode.NOT_FOUND


def test_rest_404_absence_semantics() -> None:
    soft = rest("get_po", {"po_id": "po_9"})
    assert soft.completeness is Completeness.UNKNOWN and soft.error.retriable
    hard = rest("get_po_strict", {"po_id": "po_9"})
    assert hard.completeness is Completeness.COMPLETE


def test_rest_cursor_pagination_complete() -> None:
    env = rest("list_pos", {})
    assert env.data["count"] == 5 and env.completeness is Completeness.COMPLETE


def test_rest_unconfigured_operation_denied() -> None:
    assert rest("delete_po", {"po_id": "po_1"}).error.code is EvidenceErrorCode.POLICY_DENIED


SOURCE = WebhookSource(
    source_id="payments",
    secret="env:WH",
    event_id_path="id",
    event_type_path="type",
    event_time_path="created",
    task_key_path="data.metadata.request_id",
    fields={"refund_id": "data.id", "amount_minor": "data.amount"},
)


def body(event_id="evt_1", created=None):
    return json.dumps(
        {
            "id": event_id,
            "type": "refund.succeeded",
            "created": created or int(NOW.timestamp()),
            "data": {"id": "re_1", "amount": 5000, "metadata": {"request_id": "r"}},
        }
    ).encode()


def test_webhook_signature_and_replay() -> None:
    from basecognition.security.webhooks import event_row, verify

    b = body()
    good = {"x-signature": sign("s3cret", b, timestamp=int(NOW.timestamp()))}
    payload = verify(SOURCE, "s3cret", good, b, NOW)
    store = SQLiteStore(":memory:")
    assert store.insert_webhook_event(event_row(SOURCE, payload, b, NOW))
    assert not store.insert_webhook_event(event_row(SOURCE, payload, b, NOW))  # duplicate
    with pytest.raises(WebhookRejected, match="invalid signature"):
        verify(SOURCE, "s3cret", good, b.replace(b"5000", b"9000"), NOW)
    with pytest.raises(WebhookRejected, match="tolerance"):
        verify(SOURCE, "s3cret", good, b, NOW + timedelta(hours=1))
    with pytest.raises(WebhookRejected, match="missing"):
        verify(SOURCE, "s3cret", {}, b, NOW)


def test_raw_scheme() -> None:
    from basecognition.security.webhooks import verify

    src = SOURCE.model_copy(update={"scheme": "raw"})
    b = body()
    verify(src, "k", {"X-Signature": sign("k", b)}, b, NOW)
    with pytest.raises(WebhookRejected):
        verify(src, "wrong", {"X-Signature": sign("k", b)}, b, NOW)


def test_events_provider_reads_only_authenticated_task_events() -> None:
    from basecognition.security.webhooks import event_row, verify

    store = SQLiteStore(":memory:")
    b = body()
    payload = verify(
        SOURCE, "k", {"x-signature": sign("k", b, timestamp=int(NOW.timestamp()))}, b, NOW
    )
    store.insert_webhook_event(event_row(SOURCE, payload, b, NOW))
    c = ConnectionConfig(
        connection_id="ev",
        provider_id="events",
        allowed_operations=["find_event"],
        options={"sources": ["payments"]},
    )
    ctx = CollectionContext(
        task_id="t",
        namespace="default",
        run_id="r",
        attempt=1,
        spec_id="s",
        evidence_id="ev",
        now=NOW,
        deadline=NOW,
        connection=c,
        secrets=SecretResolver({}),
    )
    req = EvidenceRequest(
        provider_id="events",
        connection_id="ev",
        operation_id="find_event",
        typed_parameters={"source": "payments", "event_type": "refund.succeeded"},
        task_key="r",
    )
    env = asyncio.run(EventsProvider(store).collect(req, ctx))
    assert env.data["amount_minor"] == 5000
    assert env.correlation.status is CorrelationStatus.TASK_BOUND
    other = asyncio.run(
        EventsProvider(store).collect(req.model_copy(update={"task_key": "x"}), ctx)
    )
    assert other.error.code is EvidenceErrorCode.NOT_FOUND and other.error.retriable
