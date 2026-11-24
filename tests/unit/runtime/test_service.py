from datetime import timedelta

import pytest

from basecognition.models.common import ContractStatus, OutcomeStatus, Scope
from basecognition.runtime.service import ReplayError, ServiceError
from basecognition.security.roles import AuthorizationError, Principal, Role
from tests.conftest import CONTRACT, INTENT, refund

AGENT = Principal(name="agent", role=Role.AGENT)
AUTH = Principal(name="portal", role=Role.INTENT_AUTHORITY)
ADMIN = Principal(name="admin", role=Role.ADMIN, namespaces=frozenset({"*"}))


def register(svc, task_id="t1", intent=INTENT, principal=AUTH, **kw):
    return svc.register_task(
        task_id=task_id, contract=CONTRACT, intent=dict(intent), principal=principal, **kw
    )


def event(svc, task_id="t1", amount=10000, event_id="e1", principal=AGENT, **extra):
    return svc.ingest_event(
        task_id,
        {
            "event_id": event_id,
            "operation": "stripe.refund",
            "arguments": {"payment_id": "pi_t", "amount_minor": amount},
            **extra,
        },
        principal=principal,
    )


def test_verified_end_to_end_and_replay_matches(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    receipt = h.service.verify("t1")
    assert receipt.status is OutcomeStatus.VERIFIED and receipt.final
    replay = h.service.replay(receipt.receipt_id)
    assert replay.matches
    assert replay.replayed.replay_of == receipt.receipt_id


def test_replay_does_not_contact_source(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    receipt = h.service.verify("t1")
    before = len(h.api.requests)
    h.api.refunds.clear()  # source changes after the fact
    assert h.service.replay(receipt.receipt_id).matches
    assert len(h.api.requests) == before


def test_registered_intent_is_immutable(harness) -> None:
    h = harness()
    register(h.service)
    assert register(h.service).task_id == "t1"  # identical re-registration is idempotent
    with pytest.raises(ServiceError, match="immutable"):
        register(h.service, intent={**INTENT, "requested_amount_minor": 5000})


def test_agent_cannot_register_authoritative_intent(harness) -> None:
    h = harness()
    with pytest.raises(AuthorizationError):
        register(h.service, principal=AGENT)
    # but may register a post-hoc task without intent
    task = h.service.register_task(task_id="t2", contract=CONTRACT, principal=AGENT)
    assert task.intent is None


def test_agent_event_cannot_override_registered_intent(harness) -> None:
    h = harness([refund("re_1", 5000)])
    register(h.service)
    # The agent "claims" a different requested amount; it is only ever an action value.
    event(h.service, amount=5000, claimed_status="success")
    r = h.service.verify("t1")
    assert r.status is OutcomeStatus.FAILED
    check = next(c for c in r.checks if c.check_id == "requested_amount_matches")
    assert check.expected == 10000


def test_action_inputs_cannot_be_registered_as_intent(harness) -> None:
    h = harness()
    with pytest.raises(ServiceError, match="attempted action"):
        register(h.service, intent={**INTENT, "attempted_amount_minor": 1})


@pytest.mark.parametrize(
    "bad",
    [
        {"requested_amount_minor": 100.0},
        {"requested_amount_minor": "10000"},
        {"requested_amount_minor": True},
        {"requested_amount_minor": 0},
        {"currency": "USD"},
        {"requested_at": "2026-11-24T12:00:00"},
        {"unknown_field": 1},
    ],
)
def test_intent_typing_enforced(harness, bad) -> None:
    h = harness()
    with pytest.raises(ServiceError):
        register(h.service, intent={**INTENT, **bad})


def test_event_dedup(harness) -> None:
    h = harness()
    register(h.service)
    _, first = event(h.service)
    _, second = event(h.service)
    assert first and not second
    assert len(h.service.events("t1")) == 1


def test_namespace_isolation(harness) -> None:
    h = harness()
    register(
        h.service,
        namespace="team-a",
        principal=Principal(name="a", role=Role.INTENT_AUTHORITY, namespaces=frozenset({"team-a"})),
    )
    outsider = Principal(name="b", role=Role.AGENT, namespaces=frozenset({"team-b"}))
    with pytest.raises(AuthorizationError):
        h.service.get_task("t1", outsider)
    with pytest.raises(AuthorizationError):
        h.service.verify("t1", principal=outsider)


def test_pending_then_resumes_same_run_then_final_at_deadline(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    first = h.service.verify("t1")
    assert first.status is OutcomeStatus.PENDING and not first.final
    h.api.refunds[0]["status"] = "succeeded"
    h.clock.advance(timedelta(minutes=5))
    second = h.service.verify("t1")
    assert second.run_id == first.run_id and second.attempt == 2
    assert second.previous_receipt_id == first.receipt_id
    assert second.status is OutcomeStatus.VERIFIED and second.final
    # A new verify after a terminal receipt starts a new run; history is never rewritten.
    third = h.service.verify("t1")
    assert third.run_id != first.run_id
    assert h.service.get_receipt(second.receipt_id).status is OutcomeStatus.VERIFIED


def test_pending_past_deadline_becomes_inconclusive_not_verified(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    h.clock.advance(timedelta(hours=25))
    r = h.service.verify("t1")
    assert r.status is OutcomeStatus.INCONCLUSIVE and r.final and r.deadline_passed


def test_absent_record_fails_only_after_deadline(harness) -> None:
    h = harness([])
    register(h.service)
    event(h.service)
    assert h.service.verify("t1").status is OutcomeStatus.PENDING
    forced = h.service.verify("t1", force_final=True)
    assert forced.status is OutcomeStatus.INCONCLUSIVE  # budget, not deadline
    h2 = harness([])
    register(h2.service, task_id="t9")
    h2.clock.advance(timedelta(hours=25))
    assert h2.service.verify("t9").status is OutcomeStatus.FAILED


def test_restart_resumes_pending_run(harness, tmp_path) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    first = h.service.verify("t1")
    h.service.store.close()
    h.api.refunds[0]["status"] = "succeeded"
    restarted = h.make_service()
    second = restarted.verify("t1")
    assert second.run_id == first.run_id and second.status is OutcomeStatus.VERIFIED


def test_revoked_contract_blocks_new_runs_but_keeps_history(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    old = h.service.verify("t1")
    with pytest.raises(AuthorizationError):
        h.service.transition_contract(CONTRACT, ContractStatus.REVOKED, principal=AGENT)
    h.service.transition_contract(CONTRACT, ContractStatus.REVOKED, principal=ADMIN, reason="test")
    assert h.service.verify("t1").status is OutcomeStatus.UNSUPPORTED
    assert h.service.get_receipt(old.receipt_id).status is OutcomeStatus.VERIFIED
    with pytest.raises(ServiceError, match="unsupported"):
        register(h.service, task_id="t3")


def test_unknown_contract_is_unsupported(harness) -> None:
    h = harness()
    with pytest.raises(ServiceError, match="unsupported"):
        h.service.register_task(task_id="x", contract="nope.thing@1.0.0", principal=AUTH)
    with pytest.raises(ServiceError, match="unsupported"):
        h.service.register_task(task_id="x", operation="stripe.teleport", principal=AUTH)


def test_alias_resolution_from_trusted_operation(harness) -> None:
    h = harness()
    task = h.service.register_task(
        task_id="x", intent={"operation": "stripe.refund", **INTENT}, principal=AUTH
    )
    assert task.contract_ref == CONTRACT


def test_replay_fails_when_evidence_deleted(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    r = h.service.verify("t1")
    h.service.store.delete_evidence_content(r.run_id, h.clock())
    with pytest.raises(ReplayError, match="deleted"):
        h.service.replay(r.receipt_id)


def test_replay_detects_tampered_evidence(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    r = h.service.verify("t1")
    conn = h.service.store._conn
    row = conn.execute("SELECT evidence_id, envelope_json FROM evidence_snapshots").fetchone()
    tampered = row[1].replace('"amount_minor":10000', '"amount_minor":99')
    conn.execute(
        "UPDATE evidence_snapshots SET envelope_json=? WHERE evidence_id=?", (tampered, row[0])
    )
    with pytest.raises(ReplayError, match="digest"):
        h.service.replay(r.receipt_id)


def test_action_only_scope(harness) -> None:
    h = harness([refund("re_1", 5000)])
    register(h.service, scopes=[Scope.ACTION])
    event(h.service, amount=5000)
    r = h.service.verify("t1")
    assert r.status is OutcomeStatus.VERIFIED
    assert any("not a verified end-to-end task" in x for x in r.limitations)


def test_receipt_contains_required_fields(harness) -> None:
    h = harness([refund("re_1")])
    register(h.service)
    event(h.service)
    r = h.service.verify("t1").model_dump(mode="json")
    for key in (
        "contract_digests",
        "evidence_digest",
        "inputs_digest",
        "runtime_version",
        "expression_dialect",
        "coverage",
        "limitations",
        "semantic_digest",
        "evidence",
    ):
        assert r[key]
    ev = r["evidence"][0]
    assert ev["source_identity"] == "acct_test" and ev["digest"].startswith("sha256:")
