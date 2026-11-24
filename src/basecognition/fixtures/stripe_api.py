"""A small Stripe-compatible *fixture* API (read endpoints only) for offline demos and tests.

It mimics the documented shapes of ``GET /v1/account`` and ``GET /v1/refunds`` (list object with
``data``/``has_more``, newest first, ``starting_after`` cursor). It is not Stripe and is never
used against live systems.
"""

from __future__ import annotations

import json
from typing import Any

import httpx


class StripeFixtureAPI:
    def __init__(self, dataset: dict[str, Any]) -> None:
        self.account = dataset.get("account", "acct_fixture")
        self.refunds: list[dict[str, Any]] = list(dataset.get("refunds", []))
        self.objects: dict[str, dict[str, Any]] = {
            o["id"]: o
            for o in [*dataset.get("payment_intents", []), *dataset.get("subscriptions", [])]
        }
        self.page_size = int(dataset.get("page_size", 100))
        self.failure: dict[str, Any] | None = dataset.get("failure")
        self.api_key = dataset.get("api_key")
        self.requests: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        if request.method != "GET":
            return _json(405, {"error": {"message": "fixture is read-only"}})
        if self.api_key and request.headers.get("authorization") != f"Bearer {self.api_key}":
            return _json(401, {"error": {"message": "invalid api key"}})
        if self.failure and request.url.path in self.failure.get("paths", [request.url.path]):
            return _json(int(self.failure["status"]), {"error": {"message": "fixture failure"}})
        if request.url.path == "/v1/account":
            return _json(200, {"id": self.account, "object": "account"})
        if request.url.path == "/v1/refunds":
            return self._list_refunds(request)
        for prefix in ("/v1/payment_intents/", "/v1/subscriptions/"):
            if request.url.path.startswith(prefix):
                obj = self.objects.get(request.url.path[len(prefix) :])
                if obj is None:
                    return _json(404, {"error": {"message": "No such object"}})
                return _json(200, obj)
        return _json(404, {"error": {"message": "not found"}})

    def _list_refunds(self, request: httpx.Request) -> httpx.Response:
        q = request.url.params
        items = sorted(self.refunds, key=lambda r: (-int(r["created"]), r["id"]))
        if "payment_intent" in q:
            items = [r for r in items if r.get("payment_intent") == q["payment_intent"]]
        if "charge" in q:
            items = [r for r in items if r.get("charge") == q["charge"]]
        limit = min(int(q.get("limit", 10)), 100, self.page_size)
        if "starting_after" in q:
            ids = [r["id"] for r in items]
            if q["starting_after"] not in ids:
                return _json(400, {"error": {"message": "bad cursor"}})
            items = items[ids.index(q["starting_after"]) + 1 :]
        page = items[:limit]
        return _json(
            200,
            {"object": "list", "url": "/v1/refunds", "data": page, "has_more": len(items) > limit},
        )


def _json(status: int, body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )
