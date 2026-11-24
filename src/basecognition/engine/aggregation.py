"""Explicit status aggregation rules (§8.1).

Three levels, each a small explicit table rather than an ad hoc chain of conditionals:

1. **Scope status** from the verdicts of the *required* assertions in that scope.
2. **Outcome status** from the statuses of the scopes the caller asked to verify.
3. **Receipt status** from the statuses of the *required* outcomes (composites).

Precedence everywhere: FAILED > INCONCLUSIVE/UNSUPPORTED > PENDING > VERIFIED. Optional checks
and optional outcomes are reported but can never change a status in either direction.
"""

from __future__ import annotations

from collections.abc import Iterable

from basecognition.models.common import AssertionVerdict, OutcomeStatus

#: Required-assertion verdict → contribution to its scope status.
VERDICT_TO_STATUS: dict[AssertionVerdict, OutcomeStatus] = {
    AssertionVerdict.PASS: OutcomeStatus.VERIFIED,
    AssertionVerdict.FAIL: OutcomeStatus.FAILED,
    AssertionVerdict.PENDING: OutcomeStatus.PENDING,
    AssertionVerdict.UNKNOWN: OutcomeStatus.INCONCLUSIVE,
    # A required assertion that could not be assessed leaves its scope unresolved.
    AssertionVerdict.NOT_ASSESSED: OutcomeStatus.INCONCLUSIVE,
}

#: Lower rank dominates.
_RANK: dict[OutcomeStatus, int] = {
    OutcomeStatus.FAILED: 0,
    OutcomeStatus.INCONCLUSIVE: 1,
    OutcomeStatus.UNSUPPORTED: 1,
    OutcomeStatus.NOT_ASSESSED: 1,
    OutcomeStatus.PENDING: 2,
    OutcomeStatus.VERIFIED: 3,
}


def scope_status(required_verdicts: Iterable[AssertionVerdict]) -> OutcomeStatus:
    """Status of one scope from its required assertion verdicts.

    No required assertions → NOT_ASSESSED (the scope was not evaluated, which is not success).
    """
    statuses = [VERDICT_TO_STATUS[v] for v in required_verdicts]
    if not statuses:
        return OutcomeStatus.NOT_ASSESSED
    return _combine(statuses)


def outcome_status(requested_scope_statuses: Iterable[OutcomeStatus]) -> OutcomeStatus:
    """Status of an expected outcome from the statuses of the scopes that were requested.

    A requested scope that was NOT_ASSESSED is unresolved, so the outcome is INCONCLUSIVE
    (e.g. intent requested but no authoritative intent was supplied). No requested scopes at all
    is INCONCLUSIVE, never VERIFIED.
    """
    statuses: list[OutcomeStatus] = [
        OutcomeStatus.INCONCLUSIVE if s is OutcomeStatus.NOT_ASSESSED else s
        for s in requested_scope_statuses
    ]
    if not statuses:
        return OutcomeStatus.INCONCLUSIVE
    return _combine(statuses)


def receipt_status(required_outcome_statuses: Iterable[OutcomeStatus]) -> OutcomeStatus:
    """Overall status from required outcomes.

    All required outcomes UNSUPPORTED → UNSUPPORTED. Some unsupported → INCONCLUSIVE unless a
    required failure is established. No required outcomes → INCONCLUSIVE.
    """
    statuses = list(required_outcome_statuses)
    if not statuses:
        return OutcomeStatus.INCONCLUSIVE
    if all(s is OutcomeStatus.UNSUPPORTED for s in statuses):
        return OutcomeStatus.UNSUPPORTED
    normalized: list[OutcomeStatus] = [
        OutcomeStatus.INCONCLUSIVE
        if s in (OutcomeStatus.UNSUPPORTED, OutcomeStatus.NOT_ASSESSED)
        else s
        for s in statuses
    ]
    return _combine(normalized)


def _combine(statuses: list[OutcomeStatus]) -> OutcomeStatus:
    worst = min(statuses, key=lambda s: _RANK[s])
    if worst in (OutcomeStatus.UNSUPPORTED, OutcomeStatus.NOT_ASSESSED):
        return OutcomeStatus.INCONCLUSIVE
    return worst


def display_label(status: OutcomeStatus, verified: int, required: int) -> str:
    """Human label for multi-outcome receipts; never a second success status."""
    if status is OutcomeStatus.VERIFIED:
        return "VERIFIED"
    if 0 < verified < required:
        return f"PARTIALLY_VERIFIED ({verified}/{required} required outcomes verified)"
    return status.value
