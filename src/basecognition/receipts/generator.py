"""Build versioned verification receipts from evaluations (§4.9, §9)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from basecognition._version import EXPRESSION_DIALECT, RUNTIME_VERSION
from basecognition.canonical import digest
from basecognition.engine.aggregation import display_label, receipt_status
from basecognition.engine.evaluator import OutcomeEvaluation
from basecognition.models.common import (
    AUTHORITATIVE_INTENT_ORIGINS,
    ClaimType,
    IntentOriginKind,
    OutcomeStatus,
    Scope,
)
from basecognition.models.evidence import EvidenceEnvelope
from basecognition.models.instance import ContractInstance
from basecognition.models.receipt import (
    ContractRef,
    Coverage,
    EvidenceSummary,
    OutcomeResult,
    ScopeResult,
    VerificationReceipt,
)
from basecognition.models.task import IntentOrigin, TaskContext


@dataclass(frozen=True)
class EvaluatedOutcome:
    evaluation: OutcomeEvaluation
    instance: ContractInstance
    contract_ref: ContractRef
    required: bool
    limitations: tuple[str, ...]
    envelopes: dict[str, EvidenceEnvelope]
    evidence_digests: dict[str, str]
    evaluation_final: bool | None = None
    deadline_passed: bool | None = None


@dataclass(frozen=True)
class UnsupportedOutcome:
    outcome_id: str
    required: bool
    reason_code: str
    summary: str
    contract_ref: ContractRef | None = None


def build_receipt(
    *,
    receipt_id: str,
    run_id: str,
    task: TaskContext,
    evaluated: list[EvaluatedOutcome],
    unsupported: list[UnsupportedOutcome],
    evaluated_at: datetime,
    issued_at: datetime,
    attempt: int,
    final: bool,
    evaluation_final: bool | None = None,
    deadline_passed: bool = False,
    previous_receipt_id: str | None = None,
    replay_of: str | None = None,
    extra_limitations: list[str] | None = None,
) -> VerificationReceipt:
    outcomes: list[OutcomeResult] = []
    checks = []
    evidence: list[EvidenceSummary] = []
    limitations: list[str] = []
    contract_digests: dict[str, str] = {}
    inputs: dict[str, Any] = {}

    for e in evaluated:
        ev = e.evaluation
        outcomes.append(
            OutcomeResult(
                outcome_id=ev.outcome_id,
                instance_id=e.instance.instance_id,
                required=e.required,
                status=ev.status,
                contract=e.contract_ref,
                intent_origin=e.instance.intent_origin,
                scopes=ev.scopes,
                reason_codes=ev.reason_codes,
                summary=_outcome_summary(ev),
                evaluation_final=e.evaluation_final,
                deadline_passed=e.deadline_passed,
            )
        )
        checks.extend(ev.checks)
        contract_digests[f"{e.contract_ref.id}@{e.contract_ref.version}"] = e.contract_ref.digest
        inputs[e.instance.instance_id] = e.instance.pinned_inputs
        for spec_id, env in sorted(e.envelopes.items()):
            evidence.append(_summarize(spec_id, env, e.evidence_digests.get(spec_id)))
        limitations.extend(e.limitations)
        limitations.extend(_derived_limitations(e))

    for u in unsupported:
        outcomes.append(
            OutcomeResult(
                outcome_id=u.outcome_id,
                required=u.required,
                status=OutcomeStatus.UNSUPPORTED,
                contract=u.contract_ref,
                intent_origin=task.intent_origin,
                scopes=[
                    ScopeResult(scope=s, status=OutcomeStatus.NOT_ASSESSED, in_scope=False)
                    for s in Scope
                ],
                reason_codes=[u.reason_code],
                summary=u.summary,
            )
        )

    if any(s.fixture for s in evidence):
        limitations.insert(0, "Fixture evidence; not a live system.")
    limitations.extend(extra_limitations or [])

    required = [o for o in outcomes if o.required]
    status = receipt_status(o.status for o in required)
    verified = sum(1 for o in required if o.status is OutcomeStatus.VERIFIED)
    unresolved = sum(
        1 for o in required if o.status not in (OutcomeStatus.VERIFIED, OutcomeStatus.FAILED)
    )
    coverage = Coverage(
        required_outcomes_identified=len(required),
        required_outcomes_verified=verified,
        unresolved_outcomes=unresolved,
        intent_completeness="declared_scope_only",
        display_label=display_label(status, verified, len(required)),
    )
    evidence_digest = digest(sorted(s.digest for s in evidence))
    inputs_digest = digest(inputs)
    semantic = {
        "status": status,
        "requested_scopes": task.requested_scopes,
        "outcomes": [o.model_dump(mode="json") for o in outcomes],
        "checks": [c.model_dump(mode="json") for c in checks],
        "contract_digests": contract_digests,
        "evidence_digest": evidence_digest,
        "inputs_digest": inputs_digest,
        "evaluated_at": evaluated_at,
        "final": final,
        "evaluation_final": final if evaluation_final is None else evaluation_final,
        "deadline_passed": deadline_passed,
        "runtime": RUNTIME_VERSION,
        "dialect": EXPRESSION_DIALECT,
    }
    return VerificationReceipt(
        receipt_id=receipt_id,
        run_id=run_id,
        task_id=task.task_id,
        namespace=task.namespace,
        status=status,
        requested_scopes=list(task.requested_scopes),
        outcomes=outcomes,
        checks=checks,
        evidence=evidence,
        coverage=coverage,
        limitations=_dedupe(limitations),
        runtime_version=RUNTIME_VERSION,
        expression_dialect=EXPRESSION_DIALECT,
        contract_digests=contract_digests,
        evidence_digest=evidence_digest,
        inputs_digest=inputs_digest,
        evaluated_at=evaluated_at,
        issued_at=issued_at,
        attempt=attempt,
        final=final,
        evaluation_final=final if evaluation_final is None else evaluation_final,
        deadline_passed=deadline_passed,
        previous_receipt_id=previous_receipt_id,
        replay_of=replay_of,
        semantic_digest=digest(semantic),
    )


def _summarize(spec_id: str, env: EvidenceEnvelope, d: str | None) -> EvidenceSummary:
    return EvidenceSummary(
        id=env.evidence_id,
        spec_id=spec_id,
        provider=env.provider_id,
        connection=env.connection_id,
        source_identity=env.source_identity,
        operation=env.operation,
        resource_ids=env.record_ids,
        completeness=env.completeness,
        correlation=env.correlation.status,
        correlation_method=env.correlation.method,
        resource_time=env.resource_time,
        collected_at=env.collected_at,
        error=f"{env.error.code.value}: {env.error.message}" if env.error else None,
        fixture=env.provenance.fixture,
        digest=d or digest(env.model_dump(mode="json")),
        rejected=[
            {"id": str(r.get("id", "")), "reason": str(r.get("reason", ""))}
            for r in env.rejected[:50]
        ],
    )


def _outcome_summary(ev: OutcomeEvaluation) -> str:
    parts = [f"{s.scope.value}={s.status.value}" for s in ev.scopes if s.in_scope]
    return ", ".join(parts)


def _derived_limitations(e: EvaluatedOutcome) -> list[str]:
    out: list[str] = []
    origin: IntentOrigin | None = e.instance.intent_origin
    if origin is None or origin.kind not in AUTHORITATIVE_INTENT_ORIGINS:
        kind = origin.kind.value if origin else "unknown"
        out.append(
            f"Intent origin is '{kind}': intent was not supplied by an authorized caller, so "
            "intent-scope checks are not assessed and the task is not verified end to end."
        )
    if origin is not None and origin.kind is IntentOriginKind.AI_EXTRACTED:
        out.append(
            "Expected values were extracted by a model; structured output is not proof "
            "of correct interpretation."
        )
    if Scope.INTENT not in e.instance.requested_scopes:
        out.append(
            "Action/policy-scoped receipt: a verified action is not a verified end-to-end task."
        )
    if e.contract_ref.claim_type is ClaimType.STATE_HOLDS:
        out.append("State-only claim: establishes the state holds, not that this agent caused it.")
    if e.contract_ref.status_at_run != "approved":
        out.append(
            f"Contract {e.contract_ref.id}@{e.contract_ref.version} was "
            f"{e.contract_ref.status_at_run} at run time."
        )
    return out


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out
