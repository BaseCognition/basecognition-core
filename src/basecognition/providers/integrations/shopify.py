"""Shopify Admin GraphQL read-side provider (API version pinned to ``2024-10``).

Uses provider-defined, reviewed GraphQL *queries* only (``POST /admin/api/<ver>/graphql.json``,
header ``X-Shopify-Access-Token``). Money is converted from decimal strings to integer minor
units. Correlation: an order is task-bound if it has the custom attribute ``bc_task_key`` equal
to the task key (or tag ``bc:<task key>``). Mapping status: fixture-tested against a
Shopify-compatible fixture; field names follow the Admin GraphQL schema but are **not
live-tested** and must be re-verified when the pinned version changes.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.providers.generic.http import GuardedHttpClient
from basecognition.providers.integrations.postgres import normalize_value

VERSION = "0.1.0"
API_VERSION = "2024-10"
SOURCE = "shopify"
ZERO_DECIMAL = frozenset({"JPY", "KRW", "VND", "CLP", "ISK", "UGX", "XAF", "XOF"})

ORDER_QUERY = """query BcOrder($id: ID!) {
  order(id: $id) {
    id name createdAt cancelledAt cancelReason displayFinancialStatus displayFulfillmentStatus
    currencyCode tags
    totalPriceSet { shopMoney { amount currencyCode } }
    customer { id }
    customAttributes { key value }
    lineItems(first: 100) { nodes { sku quantity } pageInfo { hasNextPage } }
  }
}"""

TASK_ORDERS_QUERY = """query BcTaskOrders($q: String!) {
  orders(first: 50, query: $q) {
    nodes {
      id name createdAt cancelledAt cancelReason displayFinancialStatus displayFulfillmentStatus
      currencyCode tags
      totalPriceSet { shopMoney { amount currencyCode } }
      customer { id }
      customAttributes { key value }
      lineItems(first: 100) { nodes { sku quantity } pageInfo { hasNextPage } }
    }
    pageInfo { hasNextPage }
  }
}"""

FULFILLMENTS_QUERY = """query BcFulfillments($id: ID!) {
  order(id: $id) {
    id
    fulfillments(first: 50) {
      id status createdAt
      fulfillmentLineItems(first: 100) { nodes { quantity lineItem { sku } } }
    }
  }
}"""


def to_minor(amount: Any, currency: str) -> int:
    try:
        value = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "invalid money amount") from exc
    exponent = 0 if currency.upper() in ZERO_DECIMAL else 2
    minor = value.scaleb(exponent)
    if minor != minor.to_integral_value():
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "amount has sub-minor precision")
    return int(minor)


def _gid(kind: str, value: str) -> str:
    return value if value.startswith("gid://") else f"gid://shopify/{kind}/{value}"


def normalize_order(o: dict[str, Any]) -> dict[str, Any]:
    try:
        money = o["totalPriceSet"]["shopMoney"]
        currency = str(money["currencyCode"])
        items: dict[str, int] = {}
        for node in o["lineItems"]["nodes"]:
            sku = str(node.get("sku") or "")
            items[sku] = items.get(sku, 0) + int(node["quantity"])
        return {
            "order_id": str(o["id"]),
            "name": str(o.get("name") or ""),
            "created_at": normalize_value(_dt(o["createdAt"])),
            "cancelled_at": normalize_value(_dt(o["cancelledAt"]))
            if o.get("cancelledAt")
            else None,
            "cancel_reason": o.get("cancelReason"),
            "financial_status": o.get("displayFinancialStatus"),
            "fulfillment_status": o.get("displayFulfillmentStatus"),
            "currency": currency.lower(),
            "total_minor": to_minor(money["amount"], currency),
            "customer_id": str((o.get("customer") or {}).get("id") or "") or None,
            "tags": [str(t) for t in o.get("tags", [])],
            "attributes": {str(a["key"]): str(a["value"]) for a in o.get("customAttributes", [])},
            "items": items,
            "line_items_complete": not o["lineItems"]["pageInfo"]["hasNextPage"],
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected order shape") from exc


def _dt(text: Any) -> datetime:
    if not isinstance(text, str):
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "timestamp missing")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class ShopifyProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="shopify",
            version=VERSION,
            source_type=SOURCE,
            api_version=API_VERSION,
            description="Shopify orders and fulfillments via reviewed Admin GraphQL queries.",
            permissions=["Custom app access token with read_orders (and read_fulfillments)"],
            limitations=[
                "Order creation or fulfillment is not proof of delivery.",
                "Pinned API version must be re-verified on upgrade.",
            ],
            operations=[
                OperationManifest(
                    operation_id="get_order",
                    parameters={"order_id": "string"},
                    output="order",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="find_orders_by_task_key",
                    description="Search orders tagged bc:<trusted task key> (bounded).",
                    output="{records}",
                    establishes_completeness=True,
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="list_fulfillments",
                    parameters={"order_id": "string"},
                    output="{records}",
                    establishes_completeness=True,
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            path = f"/admin/api/{API_VERSION}/graphql.json"
            if request.operation_id == "find_orders_by_task_key":
                return await self._task_orders(path, request, context, fixture)
            order_id = _gid("Order", require_str(request.typed_parameters, "order_id"))
            async with GuardedHttpClient(
                context, auth_header="X-Shopify-Access-Token", timeout=request.timeout_seconds
            ) as client:
                if request.operation_id == "get_order":
                    data_raw = await client.post_graphql(path, ORDER_QUERY, {"id": order_id})
                    order = (data_raw or {}).get("order")
                    if order is None:
                        raise ProviderError(
                            EvidenceErrorCode.NOT_FOUND, "order not found", retriable=True
                        )
                    data = normalize_order(order)
                    key = request.task_key
                    linked = bool(key) and (
                        data["attributes"].get("bc_task_key") == key or f"bc:{key}" in data["tags"]
                    )
                    corr = CorrelationInfo(
                        status=CorrelationStatus.TASK_BOUND
                        if linked
                        else CorrelationStatus.UNESTABLISHED
                        if key
                        else CorrelationStatus.RESOURCE_BOUND,
                        method="customAttributes.bc_task_key or tag bc:<task key>",
                    )
                    return envelope(
                        request,
                        context,
                        source_type=SOURCE,
                        provider_version=VERSION,
                        data=data,
                        source_identity=context.connection.account_identity,
                        record_ids=[data["order_id"]],
                        resource_time=_dt(data["created_at"]),
                        completeness=Completeness.COMPLETE
                        if data["line_items_complete"]
                        else Completeness.PARTIAL,
                        correlation=corr,
                        api_version=API_VERSION,
                        fixture=fixture,
                    )
                if request.operation_id == "list_fulfillments":
                    data_raw = await client.post_graphql(path, FULFILLMENTS_QUERY, {"id": order_id})
                    order = (data_raw or {}).get("order")
                    if order is None:
                        raise ProviderError(
                            EvidenceErrorCode.NOT_FOUND, "order not found", retriable=True
                        )
                    records = []
                    for f in order.get("fulfillments") or []:
                        items: dict[str, int] = {}
                        for n in f["fulfillmentLineItems"]["nodes"]:
                            sku = str((n.get("lineItem") or {}).get("sku") or "")
                            items[sku] = items.get(sku, 0) + int(n["quantity"])
                        records.append(
                            {
                                "fulfillment_id": str(f["id"]),
                                "status": str(f["status"]).lower(),
                                "created_at": normalize_value(_dt(f["createdAt"])),
                                "items": items,
                            }
                        )
                    return envelope(
                        request,
                        context,
                        source_type=SOURCE,
                        provider_version=VERSION,
                        data={"order_id": order_id, "records": records, "count": len(records)},
                        source_identity=context.connection.account_identity,
                        record_ids=[order_id],
                        completeness=Completeness.COMPLETE,
                        correlation=CorrelationInfo(
                            status=CorrelationStatus.RESOURCE_BOUND, method="order id"
                        ),
                        api_version=API_VERSION,
                        fixture=fixture,
                    )
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "unsupported operation")
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    async def _task_orders(
        self, path: str, request: EvidenceRequest, context: CollectionContext, fixture: bool
    ) -> EvidenceEnvelope:
        key = request.task_key
        if not key or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
            raise ProviderError(
                EvidenceErrorCode.CORRELATION_UNESTABLISHED,
                "no usable trusted task key for an order search",
            )
        async with GuardedHttpClient(
            context, auth_header="X-Shopify-Access-Token", timeout=request.timeout_seconds
        ) as client:
            raw = await client.post_graphql(path, TASK_ORDERS_QUERY, {"q": f"tag:'bc:{key}'"})
        orders = (raw or {}).get("orders") or {}
        nodes = orders.get("nodes")
        if not isinstance(nodes, list):
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected orders shape")
        records = [normalize_order(n) for n in nodes]
        linked = [
            r
            for r in records
            if f"bc:{key}" in r["tags"] or r["attributes"].get("bc_task_key") == key
        ]
        if request.not_before is not None:
            linked = [r for r in linked if _dt(r["created_at"]) >= request.not_before]
        complete = not (orders.get("pageInfo") or {}).get("hasNextPage", False)
        env = envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={"records": linked, "count": len(linked)},
            source_identity=context.connection.account_identity,
            record_ids=[r["order_id"] for r in linked],
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            correlation=CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND, method="order search tag bc:<task key>"
            ),
            api_version=API_VERSION,
            fixture=fixture,
        )
        return env.model_copy(update={"time_filtered": request.not_before is not None})
