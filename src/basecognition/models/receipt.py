"""Verification receipts and their parts (receipt schema v1)."""

from __future__ import annotations

from pydantic import Field

from basecognition.models.common import (
    SCHEMA_VERSION,
    AssertionVerdict,
    AwareDatetime,
    ClaimType,
    Completeness,
    CorrelationStatus,
    JSONValue,
    OutcomeStatus,
    Scope,
    StrictModel,
)
from basecognition.models.task import IntentOrigin


class AssertionResult(StrictModel):
    check_id: str
    outcome_id: str
    scope: Scope
    required: bool
    verdict: AssertionVerdict
    reason_code: str
    expected: JSONValue = None
    observed: JSONValue = None
    evidence_ids: list[str] = Field(default_factory=list)
    message: str = ""


class ScopeResult(StrictModel):
    scope: Scope
    status: OutcomeStatus
    in_scope: bool
    summary: str = ""


class ContractRef(StrictModel):
    id: str
    version: str
    digest: str
    status_at_run: str
    claim_type: ClaimType | None = None


class OutcomeResult(StrictModel):
    outcome_id: str
    instance_id: str | None = None
    required: bool
    status: OutcomeStatus
    contract: ContractRef | None
    intent_origin: IntentOrigin | None
    scopes: list[ScopeResult]
    reason_codes: list[str] = Field(default_factory=list)
    summary: str = ""
    #: Per-outcome evaluation context (composites have per-child deadlines).
    evaluation_final: bool | None = None
    deadline_passed: bool | None = None


class EvidenceSummary(StrictModel):
    id: str
    spec_id: str
    provider: str
    connection: str
    source_identity: str | None
    operation: str
    resource_ids: list[str]
    collection_method: str = "independent_read"
    completeness: Completeness
    correlation: CorrelationStatus
    correlation_method: str = ""
    resource_time: AwareDatetime | None = None
    collected_at: AwareDatetime
    error: str | None = None
    fixture: bool = False
    digest: str
    available_for_replay: bool = True
    #: Records the provider examined and rejected (ids and reasons only).
    rejected: list[dict[str, str]] = Field(default_factory=list)


class Coverage(StrictModel):
    required_outcomes_identified: int
    required_outcomes_verified: int
    unresolved_outcomes: int
    intent_completeness: str = "declared_scope_only"
    display_label: str


class VerificationReceipt(StrictModel):
    schema_version: int = SCHEMA_VERSION
    receipt_id: str
    run_id: str
    task_id: str
    namespace: str
    status: OutcomeStatus
    method: str = "DETERMINISTIC"
    requested_scopes: list[Scope]
    outcomes: list[OutcomeResult]
    checks: list[AssertionResult]
    evidence: list[EvidenceSummary]
    coverage: Coverage
    limitations: list[str]
    runtime_version: str
    expression_dialect: str
    contract_digests: dict[str, str]
    evidence_digest: str
    inputs_digest: str
    #: Fixed evaluation instant used as ``now`` (replay reuses it).
    evaluated_at: AwareDatetime
    issued_at: AwareDatetime
    attempt: int = 1
    #: True when no further attempts will be made (terminal receipt).
    final: bool
    #: Exact evaluation context used (replay reuses it verbatim).
    evaluation_final: bool
    deadline_passed: bool
    previous_receipt_id: str | None = None
    replay_of: str | None = None
    #: Digest over the semantic content (excludes envelope metadata such as ids/issued_at).
    semantic_digest: str
