"""Zendesk-, Shopify- and Gmail-compatible *fixture* APIs (read-only) for tests and demos."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx


def _json(status: int, body: Any) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )


class _Base:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.failure: int | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        if self.failure:
            return _json(self.failure, {"error": "fixture failure"})
        return self.handle(request)

    def handle(self, request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise NotImplementedError


class ZendeskFixtureAPI(_Base):
    def __init__(self, dataset: dict[str, Any]) -> None:
        super().__init__()
        self.tickets = {int(t["id"]): t for t in dataset.get("tickets", [])}
        self.audits: dict[int, list[dict[str, Any]]] = {
            int(k): v for k, v in dataset.get("audits", {}).items()
        }
        self.failure = dataset.get("failure")

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            return _json(405, {"error": "read-only fixture"})
        if m := re.match(r"^/api/v2/tickets/(\d+)\.json$", request.url.path):
            t = self.tickets.get(int(m.group(1)))
            return _json(200, {"ticket": t}) if t else _json(404, {"error": "RecordNotFound"})
        if m := re.match(r"^/api/v2/tickets/(\d+)/audits\.json$", request.url.path):
            audits = self.audits.get(int(m.group(1)), [])
            after = int(request.url.params.get("page[after]") or 0)
            size = 2
            chunk = audits[after : after + size]
            more = after + size < len(audits)
            return _json(
                200,
                {"audits": chunk, "meta": {"has_more": more, "after_cursor": str(after + size)}},
            )
        return _json(404, {"error": "not found"})


class ShopifyFixtureAPI(_Base):
    def __init__(self, dataset: dict[str, Any]) -> None:
        super().__init__()
        self.orders = {o["id"]: o for o in dataset.get("orders", [])}
        self.failure = dataset.get("failure")

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or not request.url.path.endswith("/graphql.json"):
            return _json(404, {"errors": [{"message": "not found"}]})
        body = json.loads(request.content)
        query = str(body.get("query", ""))
        if "mutation" in query:
            return _json(400, {"errors": [{"message": "fixture refuses mutations"}]})
        if "orders(" in query:
            q = str(body.get("variables", {}).get("q", ""))
            key = q.removeprefix("tag:'bc:").removesuffix("'")
            hits = [
                o
                for o in self.orders.values()
                if f"bc:{key}" in o.get("tags", [])
                or o.get("attributes", {}).get("bc_task_key") == key
            ]
            return _json(
                200,
                {
                    "data": {
                        "orders": {
                            "nodes": [_order_json(o) for o in hits],
                            "pageInfo": {"hasNextPage": False},
                        }
                    }
                },
            )
        order = self.orders.get(body.get("variables", {}).get("id"))
        if order is None:
            return _json(200, {"data": {"order": None}})
        if "fulfillments" in query:
            return _json(
                200,
                {
                    "data": {
                        "order": {
                            "id": order["id"],
                            "fulfillments": [
                                {
                                    "id": f["id"],
                                    "status": f["status"],
                                    "createdAt": f["created_at"],
                                    "fulfillmentLineItems": {
                                        "nodes": [
                                            {"quantity": q, "lineItem": {"sku": sku}}
                                            for sku, q in f["items"].items()
                                        ]
                                    },
                                }
                                for f in order.get("fulfillments", [])
                            ],
                        }
                    }
                },
            )
        return _json(200, {"data": {"order": _order_json(order)}})


def _order_json(order: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": order["id"],
        "name": order.get("name", "#1001"),
        "createdAt": order["created_at"],
        "cancelledAt": order.get("cancelled_at"),
        "cancelReason": order.get("cancel_reason"),
        "displayFinancialStatus": order.get("financial_status", "PAID"),
        "displayFulfillmentStatus": order.get("fulfillment_status", "UNFULFILLED"),
        "currencyCode": order.get("currency", "USD"),
        "tags": order.get("tags", []),
        "totalPriceSet": {
            "shopMoney": {"amount": order["total"], "currencyCode": order.get("currency", "USD")}
        },
        "customer": {"id": order["customer_id"]} if order.get("customer_id") else None,
        "customAttributes": [
            {"key": k, "value": v} for k, v in order.get("attributes", {}).items()
        ],
        "lineItems": {
            "nodes": [{"sku": s, "quantity": q} for s, q in order.get("items", {}).items()],
            "pageInfo": {"hasNextPage": False},
        },
    }


class GmailFixtureAPI(_Base):
    def __init__(self, dataset: dict[str, Any]) -> None:
        super().__init__()
        self.mailbox = dataset.get("mailbox", "agent@example.test")
        self.messages = {m["id"]: m for m in dataset.get("messages", [])}
        self.drafts = {d["id"]: d for d in dataset.get("drafts", [])}
        self.failure = dataset.get("failure")

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            return _json(405, {"error": "read-only fixture"})
        path = request.url.path
        if path == "/gmail/v1/users/me/profile":
            return _json(200, {"emailAddress": self.mailbox})
        if m := re.match(r"^/gmail/v1/users/me/messages/([A-Za-z0-9_-]+)$", path):
            msg = self.messages.get(m.group(1))
            return _json(200, _gmail_message(msg)) if msg else _json(404, {"error": "nf"})
        if m := re.match(r"^/gmail/v1/users/me/drafts/([A-Za-z0-9_-]+)$", path):
            d = self.drafts.get(m.group(1))
            return (
                _json(200, {"id": d["id"], "message": _gmail_message(d["message"])})
                if d
                else _json(404, {"error": "nf"})
            )
        return _json(404, {"error": "not found"})


def _gmail_message(m: dict[str, Any]) -> dict[str, Any]:
    headers = [{"name": k, "value": v} for k, v in m.get("headers", {}).items()]
    body = base64.urlsafe_b64encode(m.get("body", "").encode()).decode().rstrip("=")
    parts = [{"mimeType": "text/plain", "body": {"data": body, "size": len(m.get("body", ""))}}]
    for a in m.get("attachments", []):
        parts.append(
            {
                "mimeType": a.get("mime", "application/pdf"),
                "filename": a["filename"],
                "body": {"attachmentId": a.get("id", "att_1"), "size": a.get("size", 10)},
            }
        )
    return {
        "id": m["id"],
        "threadId": m.get("thread_id", "th_1"),
        "labelIds": m.get("labels", []),
        "internalDate": str(m["internal_date_ms"]),
        "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": parts},
    }
