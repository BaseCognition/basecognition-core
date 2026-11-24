import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st

from basecognition.engine.aggregation import (
    display_label,
    outcome_status,
    receipt_status,
    scope_status,
)
from basecognition.models.common import AssertionVerdict as V
from basecognition.models.common import OutcomeStatus as S

# ---------------------------------------------------------------- scope level: exhaustive table


def expected_scope(verdicts: tuple[V, ...]) -> S:
    if not verdicts:
        return S.NOT_ASSESSED
    if V.FAIL in verdicts:
        return S.FAILED
    if V.UNKNOWN in verdicts or V.NOT_ASSESSED in verdicts:
        return S.INCONCLUSIVE
    if V.PENDING in verdicts:
        return S.PENDING
    return S.VERIFIED


@pytest.mark.parametrize(
    "verdicts",
    [combo for n in range(4) for combo in itertools.product(list(V), repeat=n)],
)
def test_scope_status_exhaustive(verdicts: tuple[V, ...]) -> None:
    assert scope_status(verdicts) is expected_scope(verdicts)


def test_scope_examples() -> None:
    assert scope_status([V.PASS, V.PASS]) is S.VERIFIED
    assert scope_status([V.PASS, V.FAIL]) is S.FAILED
    assert scope_status([V.PASS, V.PENDING]) is S.PENDING
    assert scope_status([V.PENDING, V.UNKNOWN]) is S.INCONCLUSIVE
    assert scope_status([V.UNKNOWN, V.FAIL]) is S.FAILED
    assert scope_status([]) is S.NOT_ASSESSED


# ---------------------------------------------------------------- outcome level

ALL_SCOPE_STATUSES = list(S)


@pytest.mark.parametrize(
    "statuses",
    [combo for n in range(4) for combo in itertools.product(ALL_SCOPE_STATUSES, repeat=n)],
)
def test_outcome_status_exhaustive(statuses: tuple[S, ...]) -> None:
    result = outcome_status(statuses)
    if not statuses:
        assert result is S.INCONCLUSIVE
    elif S.FAILED in statuses:
        assert result is S.FAILED
    elif any(s in (S.INCONCLUSIVE, S.UNSUPPORTED, S.NOT_ASSESSED) for s in statuses):
        assert result is S.INCONCLUSIVE
    elif S.PENDING in statuses:
        assert result is S.PENDING
    else:
        assert result is S.VERIFIED
    assert result is not S.NOT_ASSESSED


def test_refund_mismatch_action_verified_intent_failed_is_failed() -> None:
    assert outcome_status([S.VERIFIED, S.FAILED]) is S.FAILED


def test_missing_intent_never_verified_end_to_end() -> None:
    assert outcome_status([S.VERIFIED, S.NOT_ASSESSED]) is S.INCONCLUSIVE


def test_action_only_scope_can_verify() -> None:
    assert outcome_status([S.VERIFIED]) is S.VERIFIED


# ---------------------------------------------------------------- receipt level


@pytest.mark.parametrize(
    "statuses",
    [combo for n in range(4) for combo in itertools.product(ALL_SCOPE_STATUSES, repeat=n)],
)
def test_receipt_status_exhaustive(statuses: tuple[S, ...]) -> None:
    result = receipt_status(statuses)
    if not statuses:
        assert result is S.INCONCLUSIVE
    elif all(s is S.UNSUPPORTED for s in statuses):
        assert result is S.UNSUPPORTED
    elif S.FAILED in statuses:
        assert result is S.FAILED
    elif any(s in (S.INCONCLUSIVE, S.UNSUPPORTED, S.NOT_ASSESSED) for s in statuses):
        assert result is S.INCONCLUSIVE
    elif S.PENDING in statuses:
        assert result is S.PENDING
    else:
        assert result is S.VERIFIED


def test_composite_failure_dominates_unsupported_child() -> None:
    assert receipt_status([S.UNSUPPORTED, S.FAILED]) is S.FAILED
    assert receipt_status([S.UNSUPPORTED, S.VERIFIED]) is S.INCONCLUSIVE


# ---------------------------------------------------------------- properties

verdicts = st.lists(st.sampled_from(list(V)), max_size=8)
statuses = st.lists(st.sampled_from(list(S)), max_size=8)


@given(verdicts)
def test_adding_required_fail_never_verifies(vs: list[V]) -> None:
    assert scope_status([*vs, V.FAIL]) is S.FAILED


@given(verdicts)
def test_adding_unknown_never_verifies(vs: list[V]) -> None:
    assert scope_status([*vs, V.UNKNOWN]) is not S.VERIFIED


@given(statuses)
def test_adding_failed_outcome_always_fails(ss: list[S]) -> None:
    assert receipt_status([*ss, S.FAILED]) is S.FAILED
    assert outcome_status([*ss, S.FAILED]) is S.FAILED


@given(statuses)
def test_verified_requires_all_verified(ss: list[S]) -> None:
    if receipt_status(ss) is S.VERIFIED:
        assert ss and all(s is S.VERIFIED for s in ss)
    if outcome_status(ss) is S.VERIFIED:
        assert ss and all(s is S.VERIFIED for s in ss)


@given(statuses)
def test_aggregation_order_independent(ss: list[S]) -> None:
    assert receipt_status(ss) is receipt_status(list(reversed(ss)))
    assert outcome_status(ss) is outcome_status(sorted(ss))


def test_display_label() -> None:
    assert display_label(S.VERIFIED, 2, 2) == "VERIFIED"
    assert display_label(S.FAILED, 1, 2).startswith("PARTIALLY_VERIFIED")
    assert display_label(S.INCONCLUSIVE, 0, 2) == "INCONCLUSIVE"
