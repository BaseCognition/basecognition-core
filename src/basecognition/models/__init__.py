"""Typed BaseCognition domain models."""

from basecognition.models.common import (
    AssertionVerdict,
    ClaimType,
    Completeness,
    ContractStatus,
    CorrelationStatus,
    EvidenceErrorCode,
    IntentOriginKind,
    OutcomeStatus,
    Scope,
)
from basecognition.models.contract import (
    AssertionSpec,
    CompositeContract,
    ContractTemplate,
    EvidenceSpec,
    InputSpec,
)
from basecognition.models.evidence import EvidenceEnvelope, EvidenceError, EvidenceRequest
from basecognition.models.receipt import AssertionResult, VerificationReceipt
from basecognition.models.task import ExpectedOutcome, IntentOrigin, TaskContext, ToolEvent

__all__ = [
    "AssertionResult",
    "AssertionSpec",
    "AssertionVerdict",
    "ClaimType",
    "Completeness",
    "CompositeContract",
    "ContractStatus",
    "ContractTemplate",
    "CorrelationStatus",
    "EvidenceEnvelope",
    "EvidenceError",
    "EvidenceErrorCode",
    "EvidenceRequest",
    "EvidenceSpec",
    "ExpectedOutcome",
    "InputSpec",
    "IntentOrigin",
    "IntentOriginKind",
    "OutcomeStatus",
    "Scope",
    "TaskContext",
    "ToolEvent",
    "VerificationReceipt",
]
