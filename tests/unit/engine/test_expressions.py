from datetime import UTC, datetime

import pytest

from basecognition.engine.expressions import (
    ActivationError,
    EvalOutcome,
    ExpressionError,
    compile_expression,
    to_cel,
)

ACT = {
    "inputs": {"payment_id": "pi_1", "amount": 5000, "currency": "usd", "names": ["a", "b"]},
    "evidence": {
        "refund": {"payment_id": "pi_1", "amount_minor": 5000, "status": "succeeded", "note": None},
        "list": {"records": [{"id": "r1", "amount": 10}, {"id": "r2", "amount": 20}]},
    },
    "now": datetime(2026, 11, 24, 12, 0, tzinfo=UTC),
}


def ev(expr: str, act: dict | None = None) -> EvalOutcome:
    return compile_expression(expr).evaluate(act if act is not None else ACT).outcome


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("evidence.refund.payment_id == inputs.payment_id", EvalOutcome.TRUE),
        ("evidence.refund.amount_minor == 10000", EvalOutcome.FALSE),
        ("evidence.refund.amount_minor != 10000", EvalOutcome.TRUE),
        ('evidence.refund.status in ["succeeded", "pending"]', EvalOutcome.TRUE),
        ("size(evidence.list.records) == 2", EvalOutcome.TRUE),
        ("evidence.list.records.size() == 2", EvalOutcome.TRUE),
        ("evidence.list.records.all(r, r.amount > 0)", EvalOutcome.TRUE),
        ("evidence.list.records.exists(r, r.id == 'r2')", EvalOutcome.TRUE),
        ("evidence.list.records.exists_one(r, r.amount > 15)", EvalOutcome.TRUE),
        ("sum_of(evidence.list.records.map(r, r.amount)) == 30", EvalOutcome.TRUE),
        ("distinct(evidence.list.records.map(r, r.id))", EvalOutcome.TRUE),
        ("distinct(['x', 'x'])", EvalOutcome.FALSE),
        ("within(evidence.refund.amount_minor, 5003, 5)", EvalOutcome.TRUE),
        ("within(evidence.refund.amount_minor, 5010, 5)", EvalOutcome.FALSE),
        ("abs_diff(3, 10) == 7", EvalOutcome.TRUE),
        ("count_where_eq(evidence.list.records, 'id', 'r1') == 1", EvalOutcome.TRUE),
        ("has(evidence.refund.status)", EvalOutcome.TRUE),
        ("has(evidence.refund.absent)", EvalOutcome.FALSE),
        ("evidence.refund.note == null", EvalOutcome.TRUE),
        ('now > timestamp("2026-01-01T00:00:00Z")', EvalOutcome.TRUE),
        ('now - timestamp("2026-11-24T11:00:00Z") <= duration("1h")', EvalOutcome.TRUE),
        ("inputs.currency.startsWith('us')", EvalOutcome.TRUE),
        ("'a' in inputs.names", EvalOutcome.TRUE),
    ],
)
def test_supported_primitives(expr: str, expected: EvalOutcome) -> None:
    assert ev(expr) is expected


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        # Missing fields are never coerced to false.
        ("evidence.refund.absent == 1", EvalOutcome.MISSING),
        ("evidence.nothing.amount == 1", EvalOutcome.MISSING),
        ("inputs.not_supplied == 1", EvalOutcome.MISSING),
        ("!(evidence.refund.absent == 1)", EvalOutcome.MISSING),
        # Type mismatches and null comparisons are errors, not business failures.
        ("evidence.refund.amount_minor == '5000'", EvalOutcome.TYPE_ERROR),
        ("evidence.refund.note > 1", EvalOutcome.TYPE_ERROR),
        ("sum_of(['a']) == 1", EvalOutcome.TYPE_ERROR),
        # Non-boolean results are not verdicts.
        ("evidence.refund.amount_minor", EvalOutcome.NON_BOOLEAN),
        ("1 / 0 == 1", EvalOutcome.EVAL_ERROR),
    ],
)
def test_error_classification(expr: str, expected: EvalOutcome) -> None:
    assert ev(expr) is expected


def test_missing_never_false_under_negation_or_comparison() -> None:
    for expr in [
        "evidence.refund.absent == 1",
        "evidence.refund.absent != 1",
        "!(evidence.refund.absent == 1)",
    ]:
        assert ev(expr) is EvalOutcome.MISSING


@pytest.mark.parametrize(
    "expr",
    [
        "os.system('x')",
        "__import__('os')",
        "foo(1)",
        "'a'.matches('a+')",
        "secrets.token == 'x'",
        "inputs.a.bogus_method()",
        ".evidence.x == 1",
        "x",
        "",
        "   ",
        "a ==",
        "x" * 5000,
    ],
)
def test_forbidden_or_invalid_expressions_rejected(expr: str) -> None:
    with pytest.raises(ExpressionError):
        compile_expression(expr)


def test_macro_variables_allowed_only_within_their_macro() -> None:
    compile_expression("evidence.list.records.all(r, r.amount > 0)")
    with pytest.raises(ExpressionError):
        compile_expression("r.amount > 0")


def test_deep_nesting_rejected() -> None:
    with pytest.raises(ExpressionError):
        compile_expression("(" * 300 + "true" + ")" * 300)


def test_referenced_inputs_and_evidence_extracted() -> None:
    c = compile_expression(
        "evidence.refund.amount_minor == inputs.requested_amount_minor && "
        "size(evidence.list.records) == 1"
    )
    assert c.referenced_inputs == {"requested_amount_minor"}
    assert c.referenced_evidence == {"refund", "list"}


def test_floats_rejected_in_activation() -> None:
    with pytest.raises(ActivationError):
        to_cel({"amount": 50.0})


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ActivationError):
        to_cel({"t": datetime(2026, 1, 1)})


def test_evaluation_is_deterministic() -> None:
    c = compile_expression("sum_of(evidence.list.records.map(r, r.amount)) == 30")
    results = {c.evaluate(ACT).outcome for _ in range(50)}
    assert results == {EvalOutcome.TRUE}


def test_key_comparison_functions() -> None:
    act = {
        "evidence": {"s": {"d": {"1": "a", "2": "b", "3": "c"}}, "t": {"d": {"1": "a", "2": "x"}}}
    }
    assert ev("missing_keys(evidence.s.d, evidence.t.d) == ['3']", act) is EvalOutcome.TRUE
    assert ev("changed_keys(evidence.s.d, evidence.t.d) == ['2']", act) is EvalOutcome.TRUE
    assert ev("size(missing_keys(evidence.t.d, evidence.s.d)) == 0", act) is EvalOutcome.TRUE
    assert ev("missing_keys(evidence.s.d, 1) == []", act) is EvalOutcome.TYPE_ERROR


def test_dynamic_index_access_over_expected_fields() -> None:
    act = {
        "inputs": {"f": {"status": "closed", "n": 2}},
        "evidence": {"r": {"status": "closed", "n": 2, "x": 1}},
    }
    expr = "inputs.f.all(k, k in evidence.r && evidence.r[k] == inputs.f[k])"
    assert ev(expr, act) is EvalOutcome.TRUE
    act["evidence"]["r"]["n"] = 3
    assert ev(expr, act) is EvalOutcome.FALSE
