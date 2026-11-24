"""Evidence requests and normalized evidence envelopes."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from basecognition.models.common import (
    AwareDatetime,
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    JSONValue,
    StrictModel,
)


class EvidenceRequest(StrictModel):
    provider_id: str
    connection_id: str
    operation_id: str
    typed_parameters: dict[str, JSONValue] = Field(default_factory=dict)
    #: Untrusted lookup hints (e.g. a resource id returned to the agent). Must be corroborated.
    correlation_hints: dict[str, str] = Field(default_factory=dict)
    #: Trusted task correlation key (e.g. a request id registered with the task).
    task_key: str | None = None
    not_before: AwareDatetime | None = None
    max_pages: int = Field(default=20, ge=1, le=1000)
    max_records: int = Field(default=1000, ge=1, le=100000)
    timeout_seconds: float = Field(default=10.0, gt=0, le=300)


class EvidenceError(StrictModel):
    code: EvidenceErrorCode
    message: str = Field(max_length=2000)
    retriable: bool = False


class CorrelationInfo(StrictModel):
    status: CorrelationStatus
    #: How the match was established, e.g. ``metadata.request_id == task_key``.
    method: str = ""
    details: str = ""


class Provenance(StrictModel):
    provider_version: str
    mapping_version: str = "1"
    #: Digest of the canonical request (parameters + operation), never of credentials.
    request_digest: str
    #: True when the data came from a local fixture rather than a live system.
    fixture: bool = False
    api_version: str | None = None


class EvidenceEnvelope(StrictModel):
    evidence_id: str
    spec_id: str
    provider_id: str
    connection_id: str
    source_type: str
    #: Authenticated source account/connection identity (e.g. a Stripe account id).
    source_identity: str | None
    operation: str
    record_ids: list[str] = Field(default_factory=list)
    #: Source-side creation/change time of the primary record, when known.
    resource_time: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None
    collected_at: AwareDatetime
    data: dict[str, JSONValue] | None = None
    completeness: Completeness = Completeness.UNKNOWN
    correlation: CorrelationInfo = CorrelationInfo(status=CorrelationStatus.NOT_APPLICABLE)
    error: EvidenceError | None = None
    provenance: Provenance
    #: True when the provider itself applied the request's ``not_before`` bound to every record
    #: (bounded searches); otherwise the engine requires ``resource_time``.
    time_filtered: bool = False
    #: Records the provider looked at but rejected (stale, uncorrelated, wrong account), summarized.
    rejected: list[dict[str, JSONValue]] = Field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.error is None and self.data is not None


def age_seconds(envelope: EvidenceEnvelope, now: datetime) -> float:
    return (now - envelope.collected_at).total_seconds()
