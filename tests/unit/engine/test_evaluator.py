from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from basecognition.contracts.loader import contract_digest, load_contract_file
from basecognition.engine.evaluator import ContractEvaluator, EvaluationContext
from basecognition.models.common import (
    AssertionVerdict as V,
)
from basecognition.models.common import (
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    IntentOriginKind,
    Scope,
)
from basecognition.models.common import OutcomeStatus as S
from basecognition.models.contract import ContractTemplate
from basecognition.models.evidence import (
    CorrelationInfo,
    EvidenceEnvelope,
    EvidenceError,
    Provenance,
)
from basecognition.models.instance import ContractInstance
from basecognition.models.task import IntentOrigin

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = load_contract_file(ROOT / "registry/stripe/refund_completed.yaml")
assert isinstance(CONTRACT, ContractTemplate)
EVALUATOR = ContractEvaluator(CONTRACT)

T0 = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
NOW = T0 + timedelta(minutes=5)
LIVE = EvaluationContext(now=NOW, final=False)
FINAL = EvaluationContext(now=NOW, final=True)


def instance(
    *,
    requested: int = 10000,
    attempted: int | None = 5000,
    origin: IntentOriginKind = IntentOriginKind.AUTHORIZED_STRUCTURED_REQUEST,
    scopes: tuple[Scope, ...] = (Scope.ACTION, Scope.INTENT),
) -> ContractInstance:
    inputs = {
        "payment_id": "pi_1",
        "request_id": "req_1",
        "requested_amount_minor": requested,
        "attempted_amount_minor": attempted,
        "currency": "usd",
        "requested_at": "2026-11-24T12:00:00Z",
    }
    return ContractInstance(
        instance_id="ci_1",
        task_id="task_1",
        outcome_id="refund",
        contract_id=CONTRACT.id,
        contract_version=CONTRACT.version,
        contract_digest=contract_digest(CONTRACT),
        pinned_inputs=inputs,
        input_origins={k: origin for k in inputs},
        requested_scopes=list(scopes),
        intent_origin=IntentOrigin(kind=origin),
        created_at=T0,
        deadline=T0 + timedelta(hours=24),
    )


PROV = Provenance(provider_version="test", request_digest="sha256:x", fixture=True)


def refund_env(
    *,
    amount: int = 5000,
    status: str = "succeeded",
    created: datetime = T0 + timedelta(minutes=1),
    correlation: CorrelationStatus = CorrelationStatus.TASK_BOUND,
    error: EvidenceError | None = None,
    completeness: Completeness = Completeness.COMPLETE,
) -> EvidenceEnvelope:
    data = (
        None
        if error
        else {
            "refund_id": "re_1",
            "payment_id": "pi_1",
            "amount_minor": amount,
            "currency": "usd",
            "status": status,
            "request_id": "req_1",
        }
    )
    return EvidenceEnvelope(
        evidence_id="ev_refund",
        spec_id="refund",
        provider_id="stripe",
        connection_id="payments_read",
        source_type="stripe",
        source_identity="acct_1",
        operation="find_refund_by_request",
        record_ids=["re_1"],
        resource_time=created,
        collected_at=NOW,
        data=data,
        completeness=completeness,
        correlation=CorrelationInfo(status=correlation, method="metadata.request_id"),
        error=error,
        provenance=PROV,
    )


def list_env(n: int = 1, completeness: Completeness = Completeness.COMPLETE) -> EvidenceEnvelope:
    return EvidenceEnvelope(
        evidence_id="ev_list",
        spec_id="refunds_for_request",
        provider_id="stripe",
        connection_id="payments_read",
        source_type="stripe",
        source_identity="acct_1",
        operation="list_refunds_for_request",
        collected_at=NOW,
        data={"records": [{"refund_id": f"re_{i}"} for i in range(n)]},
        completeness=completeness,
        provenance=PROV,
    )


def verdicts(result) -> dict[str, V]:
    return {c.check_id: c.verdict for c in result.checks}


def scope(result, s: Scope) -> S:
    return next(x.status for x in result.scopes if x.scope is s)


def test_mismatch_action_verified_intent_failed_overall_failed() -> None:
    r = EVALUATOR.evaluate(
        instance(), {"refund": refund_env(), "refunds_for_request": list_env()}, LIVE
    )
    assert scope(r, Scope.ACTION) is S.VERIFIED
    assert scope(r, Scope.INTENT) is S.FAILED
    assert scope(r, Scope.POLICY) is S.NOT_ASSESSED
    assert r.status is S.FAILED
    req = next(c for c in r.checks if c.check_id == "requested_amount_matches")
    assert (req.expected, req.observed) == (10000, 5000)


def test_correct_full_refund_verified() -> None:
    r = EVALUATOR.evaluate(
        instance(requested=10000, attempted=10000),
        {"refund": refund_env(amount=10000), "refunds_for_request": list_env()},
        LIVE,
    )
    assert r.status is S.VERIFIED


def test_missing_intent_never_verified_end_to_end() -> None:
    r = EVALUATOR.evaluate(
        instance(origin=IntentOriginKind.TOOL_CALL_DERIVED, requested=5000),
        {"refund": refund_env(), "refunds_for_request": list_env()},
        LIVE,
    )
    assert scope(r, Scope.ACTION) is S.VERIFIED
    assert scope(r, Scope.INTENT) is S.INCONCLUSIVE
    assert r.status is S.INCONCLUSIVE
    assert verdicts(r)["requested_amount_matches"] is V.NOT_ASSESSED


def test_ai_extracted_intent_is_assessable_but_tool_derived_is_not() -> None:
    ev = {"refund": refund_env(amount=10000), "refunds_for_request": list_env()}
    ai = EVALUATOR.evaluate(
        instance(attempted=10000, origin=IntentOriginKind.AI_EXTRACTED), ev, LIVE
    )
    assert ai.status is S.VERIFIED
    tool = EVALUATOR.evaluate(
        instance(attempted=10000, origin=IntentOriginKind.TOOL_CALL_DERIVED), ev, LIVE
    )
    assert tool.status is S.INCONCLUSIVE


def test_action_only_scope_verified_with_intent_outside_scope() -> None:
    r = EVALUATOR.evaluate(
        instance(scopes=(Scope.ACTION,)),
        {"refund": refund_env(), "refunds_for_request": list_env()},
        LIVE,
    )
    assert r.status is S.VERIFIED
    assert scope(r, Scope.INTENT) is S.NOT_ASSESSED


def test_missing_attempted_amount_is_unknown_not_substituted() -> None:
    ev = {"refund": refund_env(amount=10000), "refunds_for_request": list_env()}
    live = EVALUATOR.evaluate(instance(attempted=None), ev, LIVE)
    assert verdicts(live)["attempted_amount_matches"] is V.PENDING  # event may still arrive
    final = EVALUATOR.evaluate(instance(attempted=None), ev, FINAL)
    assert verdicts(final)["attempted_amount_matches"] is V.UNKNOWN
    assert scope(final, Scope.ACTION) is S.INCONCLUSIVE
    assert final.status is S.INCONCLUSIVE


def test_pending_processor_status_is_pending_then_inconclusive_at_deadline() -> None:
    ev = {"refund": refund_env(amount=10000, status="pending"), "refunds_for_request": list_env()}
    inst = instance(attempted=10000)
    assert EVALUATOR.evaluate(inst, ev, LIVE).status is S.PENDING
    final = EVALUATOR.evaluate(inst, ev, FINAL)
    assert final.status is S.INCONCLUSIVE
    assert "deadline_exceeded_transient" in final.reason_codes


def test_stale_record_cannot_satisfy_correlated_claim() -> None:
    ev = {
        "refund": refund_env(amount=10000, created=T0 - timedelta(days=30)),
        "refunds_for_request": list_env(),
    }
    r = EVALUATOR.evaluate(instance(attempted=10000), ev, LIVE)
    assert r.status is S.INCONCLUSIVE
    assert "stale_record" in r.reason_codes


def test_uncorrelated_record_cannot_pass() -> None:
    ev = {
        "refund": refund_env(amount=10000, correlation=CorrelationStatus.RESOURCE_BOUND),
        "refunds_for_request": list_env(),
    }
    r = EVALUATOR.evaluate(instance(attempted=10000), ev, LIVE)
    assert r.status is S.INCONCLUSIVE
    assert "correlation_unestablished" in r.reason_codes


def test_missing_evidence_pending_then_inconclusive() -> None:
    assert EVALUATOR.evaluate(instance(), {}, LIVE).status is S.PENDING
    assert EVALUATOR.evaluate(instance(), {}, FINAL).status is S.INCONCLUSIVE


@pytest.mark.parametrize(
    ("code", "live", "final"),
    [
        (EvidenceErrorCode.RATE_LIMITED, S.PENDING, S.INCONCLUSIVE),
        (EvidenceErrorCode.UNAVAILABLE, S.PENDING, S.INCONCLUSIVE),
        (EvidenceErrorCode.UNAUTHORIZED, S.INCONCLUSIVE, S.INCONCLUSIVE),
        (EvidenceErrorCode.FORBIDDEN, S.INCONCLUSIVE, S.INCONCLUSIVE),
        (EvidenceErrorCode.SCHEMA_MISMATCH, S.INCONCLUSIVE, S.INCONCLUSIVE),
    ],
)
def test_source_errors_never_pass(code: EvidenceErrorCode, live: S, final: S) -> None:
    ev = {
        "refund": refund_env(error=EvidenceError(code=code, message="x")),
        "refunds_for_request": list_env(),
    }
    assert EVALUATOR.evaluate(instance(), ev, LIVE).status is live
    assert EVALUATOR.evaluate(instance(), ev, FINAL).status is final


def test_authoritative_absence_pending_then_failed() -> None:
    absent = refund_env(
        error=EvidenceError(code=EvidenceErrorCode.NOT_FOUND, message="none"),
        completeness=Completeness.COMPLETE,
    )
    ev = {"refund": absent, "refunds_for_request": list_env(0)}
    assert EVALUATOR.evaluate(instance(), ev, LIVE).status is S.PENDING
    final = EVALUATOR.evaluate(instance(), ev, FINAL)
    assert final.status is S.FAILED
    assert "expected_record_absent" in final.reason_codes


def test_not_found_without_complete_search_is_not_failure() -> None:
    partial = refund_env(
        error=EvidenceError(code=EvidenceErrorCode.NOT_FOUND, message="404"),
        completeness=Completeness.UNKNOWN,
    )
    r = EVALUATOR.evaluate(
        instance(), {"refund": partial, "refunds_for_request": list_env()}, FINAL
    )
    assert r.status is S.INCONCLUSIVE


def test_duplicate_policy_fails_when_policy_in_scope() -> None:
    scopes = (Scope.ACTION, Scope.INTENT, Scope.POLICY)
    ev = {"refund": refund_env(amount=10000), "refunds_for_request": list_env(2)}
    r = EVALUATOR.evaluate(instance(attempted=10000, scopes=scopes), ev, LIVE)
    assert scope(r, Scope.ACTION) is S.VERIFIED
    assert scope(r, Scope.INTENT) is S.VERIFIED
    assert scope(r, Scope.POLICY) is S.FAILED
    assert r.status is S.FAILED


def test_incomplete_duplicate_search_cannot_prove_no_duplicates() -> None:
    scopes = (Scope.ACTION, Scope.INTENT, Scope.POLICY)
    ev = {
        "refund": refund_env(amount=10000),
        "refunds_for_request": list_env(1, completeness=Completeness.PARTIAL),
    }
    r = EVALUATOR.evaluate(instance(attempted=10000, scopes=scopes), ev, FINAL)
    assert scope(r, Scope.POLICY) is S.INCONCLUSIVE
    assert r.status is S.INCONCLUSIVE


def test_wrong_source_envelope_rejected() -> None:
    env = refund_env(amount=10000).model_copy(update={"connection_id": "other"})
    r = EVALUATOR.evaluate(
        instance(attempted=10000), {"refund": env, "refunds_for_request": list_env()}, LIVE
    )
    assert "evidence_source_mismatch" in r.reason_codes
    assert r.status is S.INCONCLUSIVE


def test_type_mismatch_is_unknown_not_fail() -> None:
    env = refund_env(amount=10000)
    env = env.model_copy(update={"data": {**env.data, "amount_minor": "10000"}})
    r = EVALUATOR.evaluate(
        instance(attempted=10000), {"refund": env, "refunds_for_request": list_env()}, LIVE
    )
    assert verdicts(r)["requested_amount_matches"] is V.UNKNOWN


def test_float_money_rejected() -> None:
    env = refund_env(amount=10000)
    env = env.model_copy(update={"data": {**env.data, "amount_minor": 100.0}})
    r = EVALUATOR.evaluate(
        instance(attempted=10000), {"refund": env, "refunds_for_request": list_env()}, LIVE
    )
    assert r.status is S.INCONCLUSIVE


def test_determinism() -> None:
    ev = {"refund": refund_env(), "refunds_for_request": list_env()}
    first = EVALUATOR.evaluate(instance(), ev, LIVE)
    for _ in range(20):
        again = EVALUATOR.evaluate(instance(), ev, LIVE)
        assert again.checks == first.checks and again.status is first.status


def test_instance_pinned_to_other_version_rejected() -> None:
    other = instance().model_copy(update={"contract_version": "9.9.9"})
    with pytest.raises(ValueError, match="different contract version"):
        EVALUATOR.evaluate(other, {}, LIVE)
