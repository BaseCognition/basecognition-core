"""Zendesk Support read-side provider (API v2).

Endpoints (read-only): ``GET /api/v2/tickets/{id}.json``,
``GET /api/v2/tickets/{id}/audits.json`` (cursor pagination ``page[size]``/``page[after]``).
Correlation: a ticket is task-bound if ``external_id`` equals the task key or it carries the tag
``bc-<task key>``. Mapping status: fixture-tested only; **not live-tested**.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope
from basecognition.providers.generic.http import GuardedHttpClient
from basecognition.providers.integrations.postgres import normalize_value

VERSION = "0.1.0"
SOURCE = "zendesk"
STATUSES = frozenset({"new", "open", "pending", "hold", "solved", "closed"})


def _ticket_id(params: dict[str, Any]) -> int:
    raw = params.get("ticket_id")
    if isinstance(raw, str) and raw.isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "ticket_id must be a number")
    return raw


def normalize_ticket(t: dict[str, Any]) -> dict[str, Any]:
    try:
        status = str(t["status"])
        if status not in STATUSES:
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, f"unknown status {status}")
        return {
            "ticket_id": str(t["id"]),
            "subject": str(t.get("subject") or ""),
            "status": status,
            "priority": t.get("priority"),
            "requester_id": str(t["requester_id"]) if t.get("requester_id") else None,
            "assignee_id": str(t["assignee_id"]) if t.get("assignee_id") else None,
            "tags": [str(x) for x in t.get("tags", [])],
            "external_id": t.get("external_id"),
            "custom": {
                str(f["id"]): normalize_value(f.get("value"))
                for f in t.get("custom_fields", [])
                if isinstance(f, dict)
            },
            "created_at": normalize_value(_dt(t["created_at"])),
            "updated_at": normalize_value(_dt(t["updated_at"])),
        }
    except (KeyError, TypeError) as exc:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected ticket shape") from exc


def _dt(text: Any) -> datetime:
    if not isinstance(text, str):
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "timestamp missing")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class ZendeskProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="zendesk",
            version=VERSION,
            source_type=SOURCE,
            api_version="v2",
            description="Zendesk Support tickets and audits (read-only).",
            permissions=[
                "API token for an agent with read access to the relevant tickets "
                "(Zendesk tokens are not read-only scoped; use a restricted agent)"
            ],
            limitations=["A solved/closed ticket is not proof the customer's issue is resolved."],
            operations=[
                OperationManifest(
                    operation_id="get_ticket",
                    parameters={"ticket_id": "integer"},
                    output="ticket",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="list_ticket_audits",
                    parameters={"ticket_id": "integer"},
                    output="{changes}",
                    paginated=True,
                    establishes_completeness=True,
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            tid = _ticket_id(request.typed_parameters)
            async with GuardedHttpClient(context, timeout=request.timeout_seconds) as client:
                if request.operation_id == "get_ticket":
                    body = await client.get_json(f"/api/v2/tickets/{tid}.json")
                    raw = body.get("ticket") if isinstance(body, dict) else None
                    if not isinstance(raw, dict):
                        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "no ticket object")
                    data = normalize_ticket(raw)
                    key = request.task_key
                    linked = bool(key) and (
                        data["external_id"] == key or f"bc-{key}" in data["tags"]
                    )
                    corr = CorrelationInfo(
                        status=CorrelationStatus.TASK_BOUND
                        if linked
                        else CorrelationStatus.UNESTABLISHED
                        if key
                        else CorrelationStatus.RESOURCE_BOUND,
                        method="external_id or tag bc-<task key>",
                    )
                    return envelope(
                        request,
                        context,
                        source_type=SOURCE,
                        provider_version=VERSION,
                        data=data,
                        source_identity=context.connection.account_identity,
                        record_ids=[data["ticket_id"]],
                        resource_time=_dt(data["created_at"]),
                        completeness=Completeness.COMPLETE,
                        correlation=corr,
                        fixture=fixture,
                    )
                if request.operation_id == "list_ticket_audits":
                    return await self._audits(client, tid, request, context, fixture)
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "unsupported operation")
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    async def _audits(
        self,
        client: GuardedHttpClient,
        tid: int,
        request: EvidenceRequest,
        context: CollectionContext,
        fixture: bool,
    ) -> EvidenceEnvelope:
        changes: list[dict[str, Any]] = []
        params: dict[str, Any] = {"page[size]": 100}
        complete = False
        for _ in range(request.max_pages):
            body = await client.get_json(f"/api/v2/tickets/{tid}/audits.json", params)
            audits = body.get("audits") if isinstance(body, dict) else None
            if not isinstance(audits, list):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected audits shape")
            for audit in audits:
                for ev in audit.get("events", []):
                    if ev.get("type") == "Change":
                        changes.append(
                            {
                                "audit_id": str(audit.get("id")),
                                "at": normalize_value(_dt(audit.get("created_at"))),
                                "author_id": str(audit.get("author_id")),
                                "field": str(ev.get("field_name")),
                                "value": normalize_value(ev.get("value")),
                                "previous": normalize_value(ev.get("previous_value")),
                            }
                        )
            meta = body.get("meta") or {}
            if not meta.get("has_more"):
                complete = True
                break
            params = {"page[size]": 100, "page[after]": meta.get("after_cursor")}
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={"ticket_id": str(tid), "changes": changes, "count": len(changes)},
            source_identity=context.connection.account_identity,
            record_ids=[str(tid)],
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            correlation=CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method="ticket audit trail"
            ),
            fixture=fixture,
        )
