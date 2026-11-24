"""Evidence from authenticated webhook events stored locally (never from agent claims)."""

from __future__ import annotations

from datetime import datetime

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.storage.sqlite import SQLiteStore

VERSION = "0.1.0"
SOURCE = "webhook"


class EventsProvider:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store

    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="events",
            version=VERSION,
            source_type=SOURCE,
            description="Signature-verified webhook events received by this node.",
            limitations=[
                "Webhook delivery is best-effort; absence of an event is never authoritative.",
                "An event reports a source claim, not finality.",
            ],
            operations=[
                OperationManifest(
                    operation_id="find_event",
                    parameters={"source": "string", "event_type": "string"},
                    output="latest matching authenticated event",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="list_events",
                    parameters={"source": "string", "event_type": "string"},
                    output="{records}",
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        try:
            source = require_str(request.typed_parameters, "source")
            event_type = require_str(request.typed_parameters, "event_type")
            allowed = context.connection.options.get("sources", [])
            if source not in allowed:
                raise ProviderError(
                    EvidenceErrorCode.POLICY_DENIED,
                    f"webhook source {source!r} not allowed on this connection",
                )
            rows = [
                r
                for r in self._store.find_webhook_events(source, event_type, request.task_key)
                if r["namespace"] == context.namespace
            ]
            if request.not_before is not None:
                rows = [
                    r
                    for r in rows
                    if r["event_time"]
                    and datetime.fromisoformat(r["event_time"].replace("Z", "+00:00"))
                    >= request.not_before
                ]
            if request.operation_id == "list_events":
                return envelope(
                    request,
                    context,
                    source_type=SOURCE,
                    provider_version=VERSION,
                    data={"records": rows, "count": len(rows)},
                    source_identity=source,
                    completeness=Completeness.UNKNOWN,
                )
            if not rows:
                raise ProviderError(
                    EvidenceErrorCode.NOT_FOUND,
                    "no authenticated matching event received yet",
                    retriable=True,
                )
            latest = rows[-1]
            corr = CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND
                if request.task_key and latest["task_key"] == request.task_key
                else CorrelationStatus.RESOURCE_BOUND,
                method="event task key == registered task key",
            )
            event_time = (
                datetime.fromisoformat(latest["event_time"].replace("Z", "+00:00"))
                if latest["event_time"]
                else None
            )
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data={
                    **latest["fields"],
                    "event_id": latest["event_id"],
                    "event_type": latest["event_type"],
                    "event_time": latest["event_time"],
                },
                source_identity=source,
                record_ids=[latest["event_id"]],
                resource_time=event_time,
                completeness=Completeness.UNKNOWN,
                correlation=corr,
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION
            )
