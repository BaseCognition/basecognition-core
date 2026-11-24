"""Shared enums, base model configuration and small value types."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict

SCHEMA_VERSION = 1


class StrictModel(BaseModel):
    """Base for every serialized BaseCognition model: unknown fields rejected, immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class Scope(StrEnum):
    """The three verification scopes. They are never collapsed into one unexplained verdict."""

    ACTION = "action"
    INTENT = "intent"
    POLICY = "policy"


class AssertionVerdict(StrEnum):
    PASS = "PASS"  # noqa: S105 - not a password
    FAIL = "FAIL"
    PENDING = "PENDING"
    UNKNOWN = "UNKNOWN"
    NOT_ASSESSED = "NOT_ASSESSED"


class OutcomeStatus(StrEnum):
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    PENDING = "PENDING"
    INCONCLUSIVE = "INCONCLUSIVE"
    UNSUPPORTED = "UNSUPPORTED"
    #: Only valid for an individual scope that was not evaluated (never an overall receipt status).
    NOT_ASSESSED = "NOT_ASSESSED"


class ClaimType(StrEnum):
    STATE_HOLDS = "state_holds"
    STATE_TRANSITION = "state_transition"
    EXECUTION_CORRELATED = "execution_correlated"


class IntentOriginKind(StrEnum):
    """Where an expected value came from. Only the first two are authoritative intent."""

    AUTHORIZED_STRUCTURED_REQUEST = "authorized_structured_request"
    TRUSTED_WORKFLOW = "trusted_workflow"
    AI_EXTRACTED = "ai_extracted"
    TOOL_CALL_DERIVED = "tool_call_derived"
    UNKNOWN = "unknown"


AUTHORITATIVE_INTENT_ORIGINS = frozenset(
    {IntentOriginKind.AUTHORIZED_STRUCTURED_REQUEST, IntentOriginKind.TRUSTED_WORKFLOW}
)

#: Origins whose expected values may drive intent-scope checks. AI extraction from the original
#: request qualifies only when an intent authority opted in; receipts always label it.
INTENT_ASSESSABLE_ORIGINS = AUTHORITATIVE_INTENT_ORIGINS | {IntentOriginKind.AI_EXTRACTED}


class Completeness(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class CorrelationStatus(StrEnum):
    #: Linked to this task by a trusted request key / idempotency token at the source.
    TASK_BOUND = "task_bound"
    #: Linked by a stable resource id only (does not by itself prove this task caused it).
    RESOURCE_BOUND = "resource_bound"
    #: Established by trusted before/after baseline comparison.
    BASELINE = "baseline"
    #: Correlation could not be established.
    UNESTABLISHED = "unestablished"
    #: Correlation not applicable (state-only reads).
    NOT_APPLICABLE = "not_applicable"


class ContractStatus(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    APPROVED = "approved"
    DEPRECATED = "deprecated"
    REVOKED = "revoked"


class EvidenceErrorCode(StrEnum):
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    SCHEMA_MISMATCH = "schema_mismatch"
    INCOMPLETE = "incomplete"
    INVALID_REQUEST = "invalid_request"
    CORRELATION_UNESTABLISHED = "correlation_unestablished"
    POLICY_DENIED = "policy_denied"


# ---------------------------------------------------------------------------- value types

_DURATION_RE = re.compile(r"^(\d+)(ms|s|m|h|d)$")
_DURATION_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: str) -> timedelta:
    """Parse a bounded duration literal like ``30s``, ``5m``, ``24h`` or ``7d``."""
    match = _DURATION_RE.match(value)
    if not match:
        raise ValueError(f"invalid duration {value!r}; expected e.g. '30s', '5m', '24h', '7d'")
    amount, unit = int(match.group(1)), match.group(2)
    seconds = amount * _DURATION_UNITS[unit]
    if seconds > 366 * 86400:
        raise ValueError("duration exceeds the 366 day bound")
    return timedelta(seconds=seconds)


def _check_duration(value: str) -> str:
    parse_duration(value)
    return value


Duration = Annotated[str, AfterValidator(_check_duration)]


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


AwareDatetime = Annotated[datetime, AfterValidator(_require_aware)]

_IDENT = r"[a-z][a-z0-9_]*"
CONTRACT_ID_PATTERN = rf"^{_IDENT}(\.{_IDENT})+$"
SEMVER_PATTERN = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"
IDENTIFIER_PATTERN = rf"^{_IDENT}$"

JSONValue = Any


def utcnow() -> datetime:
    return datetime.now(UTC)
