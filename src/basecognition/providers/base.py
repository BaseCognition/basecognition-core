"""Helpers shared by provider implementations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from basecognition.canonical import digest
from basecognition.evidence.provider import CollectionContext, ProviderError
from basecognition.models.common import Completeness, CorrelationStatus
from basecognition.models.evidence import (
    CorrelationInfo,
    EvidenceEnvelope,
    EvidenceError,
    EvidenceRequest,
    Provenance,
)
from basecognition.security.secrets import redact


def unix_to_dt(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def request_digest(request: EvidenceRequest) -> str:
    return digest(
        {
            "provider": request.provider_id,
            "connection": request.connection_id,
            "operation": request.operation_id,
            "parameters": request.typed_parameters,
            "task_key": request.task_key,
        }
    )


def envelope(
    request: EvidenceRequest,
    context: CollectionContext,
    *,
    source_type: str,
    provider_version: str,
    data: dict[str, Any] | None,
    source_identity: str | None,
    record_ids: list[str] | None = None,
    resource_time: datetime | None = None,
    completeness: Completeness = Completeness.UNKNOWN,
    correlation: CorrelationInfo | None = None,
    error: EvidenceError | None = None,
    rejected: list[dict[str, Any]] | None = None,
    api_version: str | None = None,
    fixture: bool = False,
) -> EvidenceEnvelope:
    return EvidenceEnvelope(
        evidence_id=context.evidence_id,
        spec_id=context.spec_id,
        provider_id=request.provider_id,
        connection_id=request.connection_id,
        source_type=source_type,
        source_identity=source_identity,
        operation=request.operation_id,
        record_ids=record_ids or [],
        resource_time=resource_time,
        observed_at=context.now,
        collected_at=context.now,
        data=data,
        completeness=completeness,
        correlation=correlation or CorrelationInfo(status=CorrelationStatus.NOT_APPLICABLE),
        error=error,
        provenance=Provenance(
            provider_version=provider_version,
            request_digest=request_digest(request),
            fixture=fixture,
            api_version=api_version,
        ),
        rejected=rejected or [],
    )


def error_envelope(
    request: EvidenceRequest,
    context: CollectionContext,
    exc: ProviderError,
    *,
    source_type: str,
    provider_version: str,
    completeness: Completeness = Completeness.UNKNOWN,
    fixture: bool = False,
) -> EvidenceEnvelope:
    return envelope(
        request,
        context,
        source_type=source_type,
        provider_version=provider_version,
        data=None,
        source_identity=context.connection.account_identity,
        completeness=completeness,
        error=EvidenceError(
            code=exc.code, message=redact(str(exc))[:2000], retriable=exc.retriable
        ),
        fixture=fixture,
    )


Handler = Callable[[EvidenceRequest, CollectionContext], Awaitable[EvidenceEnvelope]]


def require_str(params: dict[str, Any], name: str) -> str:
    from basecognition.models.common import EvidenceErrorCode

    value = params.get(name)
    if not isinstance(value, str) or not value:
        raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"parameter {name!r} is required")
    return value
