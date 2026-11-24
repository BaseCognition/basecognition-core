"""Deterministic evaluation of a contract instance against a fixed evidence snapshot.

Given the same pinned contract, typed inputs, captured evidence and evaluation context, the
result is identical. No model, network, clock or randomness is consulted here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from basecognition.engine.aggregation import outcome_status, scope_status
from basecognition.engine.expressions import (
    ActivationError,
    CompiledExpression,
    EvalOutcome,
    compile_expression,
)
from basecognition.models.common import (
    AUTHORITATIVE_INTENT_ORIGINS,
    AssertionVerdict,
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    OutcomeStatus,
    Scope,
    parse_duration,
)
from basecognition.models.contract import AssertionSpec, ContractTemplate, EvidenceSpec
from basecognition.models.evidence import EvidenceEnvelope
from basecognition.models.instance import ContractInstance
from basecognition.models.receipt import AssertionResult, ScopeResult


@dataclass(frozen=True)
class EvaluationContext:
    """Fixed inputs to an evaluation.

    ``final``: no more evidence will be awaited (deadline passed *or* polling budget exhausted).
    ``deadline_passed``: the contractual deadline itself has passed. Only a passed deadline can
    turn authoritative absence or a still-transient state into FAIL; an exhausted budget before
    the deadline yields UNKNOWN (insufficient evidence).
    """

    now: datetime
    final: bool
    deadline_passed: bool | None = None

    @property
    def past_deadline(self) -> bool:
        return self.final if self.deadline_passed is None else self.deadline_passed


class _EvState(StrEnum):
    USABLE = "usable"
    WAIT = "wait"  # could still arrive / be retried before the deadline
    ABSENT = "absent"  # complete authoritative search established no matching record
    UNUSABLE = "unusable"  # terminal: cannot support any verdict


@dataclass(frozen=True)
class _EvidenceStatus:
    state: _EvState
    reason: str
    detail: str = ""


@dataclass
class OutcomeEvaluation:
    outcome_id: str
    status: OutcomeStatus
    checks: list[AssertionResult]
    scopes: list[ScopeResult]
    reason_codes: list[str] = field(default_factory=list)

    @property
    def awaiting_evidence(self) -> bool:
        return self.status is OutcomeStatus.PENDING


_CORRELATION_ACCEPT: dict[str, frozenset[CorrelationStatus]] = {
    "task_bound": frozenset({CorrelationStatus.TASK_BOUND}),
    "resource_bound": frozenset(
        {CorrelationStatus.TASK_BOUND, CorrelationStatus.RESOURCE_BOUND, CorrelationStatus.BASELINE}
    ),
}

_RETRIABLE_CODES = frozenset(
    {
        EvidenceErrorCode.RATE_LIMITED,
        EvidenceErrorCode.UNAVAILABLE,
        EvidenceErrorCode.TIMEOUT,
        EvidenceErrorCode.INCOMPLETE,
    }
)


class ContractEvaluator:
    """Compiles a contract's expressions once and evaluates instances of it."""

    def __init__(self, contract: ContractTemplate) -> None:
        self.contract = contract
        self._specs: dict[str, EvidenceSpec] = {e.id: e for e in contract.evidence}
        self._compiled: dict[str, tuple[CompiledExpression, CompiledExpression | None]] = {}
        self._display: dict[str, tuple[CompiledExpression | None, CompiledExpression | None]] = {}
        for a in contract.assertions:
            main = compile_expression(a.expression)
            transient = compile_expression(a.transient_when) if a.transient_when else None
            self._compiled[a.id] = (main, transient)
            self._display[a.id] = (
                compile_expression(a.expect) if a.expect else None,
                compile_expression(a.observe) if a.observe else None,
            )

    # ------------------------------------------------------------------ public

    def evaluate(
        self,
        instance: ContractInstance,
        evidence: Mapping[str, EvidenceEnvelope],
        ctx: EvaluationContext,
        baseline: Mapping[str, EvidenceEnvelope] | None = None,
    ) -> OutcomeEvaluation:
        baseline = baseline or {}
        if instance.contract_id != self.contract.id or (
            instance.contract_version != self.contract.version
        ):
            raise ValueError("instance is pinned to a different contract version")
        ev_status = {
            sid: self._evidence_status(spec, instance, evidence.get(sid), ctx)
            for sid, spec in self._specs.items()
        }
        activation = self._activation(instance, evidence, ev_status, ctx)
        activation["baseline"] = {sid: env.data for sid, env in baseline.items() if env.usable}
        requested = set(instance.requested_scopes)
        intent_ok = (
            instance.intent_origin is not None
            and instance.intent_origin.kind in AUTHORITATIVE_INTENT_ORIGINS
        )
        checks = [
            self._evaluate_assertion(
                a, instance, evidence, ev_status, activation, ctx, requested, intent_ok
            )
            for a in self.contract.assertions
        ]
        scopes: list[ScopeResult] = []
        for scope in Scope:
            required_verdicts = [c.verdict for c in checks if c.scope is scope and c.required]
            in_scope = scope in requested
            if not in_scope:
                status = OutcomeStatus.NOT_ASSESSED
                summary = "Outside requested verification scope."
            else:
                status = scope_status(required_verdicts)
                summary = _scope_summary(scope, status, checks, intent_ok)
            scopes.append(
                ScopeResult(scope=scope, status=status, in_scope=in_scope, summary=summary)
            )
        overall = outcome_status(s.status for s in scopes if s.in_scope)
        reasons = sorted(
            {
                c.reason_code
                for c in checks
                if c.required and c.verdict is not AssertionVerdict.PASS and c.scope in requested
            }
        )
        return OutcomeEvaluation(instance.outcome_id, overall, checks, scopes, reasons)

    # ------------------------------------------------------------------ evidence

    def _evidence_status(
        self,
        spec: EvidenceSpec,
        instance: ContractInstance,
        env: EvidenceEnvelope | None,
        ctx: EvaluationContext,
    ) -> _EvidenceStatus:
        if env is None:
            return _EvidenceStatus(_EvState.WAIT, "missing_evidence")
        if (
            env.provider_id != spec.provider
            or env.connection_id != spec.connection
            or (env.operation != spec.operation)
        ):
            return _EvidenceStatus(_EvState.UNUSABLE, "evidence_source_mismatch")
        if env.error is not None:
            code = env.error.code
            if code is EvidenceErrorCode.NOT_FOUND:
                if env.completeness is Completeness.COMPLETE:
                    return _EvidenceStatus(
                        _EvState.ABSENT, "expected_record_absent", env.error.message
                    )
                return _EvidenceStatus(_EvState.WAIT, "record_not_found_incomplete_search")
            if code in _RETRIABLE_CODES or env.error.retriable:
                return _EvidenceStatus(_EvState.WAIT, f"source_{code.value}", env.error.message)
            return _EvidenceStatus(_EvState.UNUSABLE, f"source_{code.value}", env.error.message)
        if env.data is None:
            return _EvidenceStatus(_EvState.UNUSABLE, "evidence_without_data")
        if spec.require_complete and env.completeness is not Completeness.COMPLETE:
            return _EvidenceStatus(_EvState.WAIT, "incomplete_evidence")
        if spec.correlation != "none":
            accepted = _CORRELATION_ACCEPT[spec.correlation]
            if env.correlation.status not in accepted:
                return _EvidenceStatus(
                    _EvState.UNUSABLE, "correlation_unestablished", env.correlation.details
                )
            not_before = self._not_before(instance)
            if not_before is not None:
                if env.resource_time is None and not env.time_filtered:
                    return _EvidenceStatus(_EvState.UNUSABLE, "resource_time_unknown")
                if env.resource_time is not None and env.resource_time < not_before:
                    return _EvidenceStatus(_EvState.UNUSABLE, "stale_record")
        if spec.max_age is not None:
            age = ctx.now - env.collected_at
            if age > parse_duration(spec.max_age):
                return _EvidenceStatus(_EvState.WAIT, "stale_evidence_snapshot")
        return _EvidenceStatus(_EvState.USABLE, "ok")

    def _not_before(self, instance: ContractInstance) -> datetime | None:
        binding = self.contract.correlation.not_before
        if binding is None:
            return None
        name = binding.input_name()
        value = instance.pinned_inputs.get(name) if name else None
        if value is None:
            return None
        return _as_datetime(value)

    # ------------------------------------------------------------------ assertions

    def _activation(
        self,
        instance: ContractInstance,
        evidence: Mapping[str, EvidenceEnvelope],
        ev_status: Mapping[str, _EvidenceStatus],
        ctx: EvaluationContext,
    ) -> dict[str, Any]:
        inputs: dict[str, Any] = {}
        for name, value in instance.pinned_inputs.items():
            spec = self.contract.inputs.get(name)
            if spec is not None and spec.type == "timestamp" and value is not None:
                inputs[name] = _as_datetime(value)
            else:
                inputs[name] = value
        usable = {
            sid: evidence[sid].data for sid, st in ev_status.items() if st.state is _EvState.USABLE
        }
        return {
            "inputs": inputs,
            "evidence": usable,
            "baseline": {},
            "policy": {},
            "task": {"task_id": instance.task_id, "namespace": instance.namespace},
            "now": ctx.now,
        }

    def _evaluate_assertion(
        self,
        a: AssertionSpec,
        instance: ContractInstance,
        evidence: Mapping[str, EvidenceEnvelope],
        ev_status: Mapping[str, _EvidenceStatus],
        activation: dict[str, Any],
        ctx: EvaluationContext,
        requested: set[Scope],
        intent_ok: bool,
    ) -> AssertionResult:
        main, transient = self._compiled[a.id]
        prereqs = sorted(set(a.requires) | (main.referenced_evidence & set(self._specs)))
        evidence_ids = [evidence[p].evidence_id for p in prereqs if p in evidence]
        expected, observed = _summaries(a.expression, activation)
        expect_expr, observe_expr = self._display[a.id]
        if expect_expr is not None:
            expected = expect_expr.observe(activation)
        if observe_expr is not None:
            observed = observe_expr.observe(activation)

        applicable = all(instance.pinned_inputs.get(n) is not None for n in a.applies_if_inputs)

        def result(verdict: AssertionVerdict, reason: str, message: str = "") -> AssertionResult:
            return AssertionResult(
                check_id=a.id,
                outcome_id=instance.outcome_id,
                scope=a.scope,
                required=a.required and applicable,
                verdict=verdict,
                reason_code=reason,
                expected=expected,
                observed=observed,
                evidence_ids=evidence_ids,
                message=message,
            )

        if not applicable:
            return result(AssertionVerdict.NOT_ASSESSED, "not_applicable_input_absent")
        if a.scope not in requested and a.required:
            # Optional checks are still evaluated (informational; they never change a status).
            return result(AssertionVerdict.NOT_ASSESSED, "out_of_scope")
        if a.scope is Scope.INTENT and not intent_ok:
            return result(
                AssertionVerdict.NOT_ASSESSED,
                "intent_not_authoritative",
                "No authorized original intent was supplied for this outcome.",
            )
        if a.scope is Scope.INTENT:
            derived = sorted(
                n
                for n in main.referenced_inputs
                if instance.input_origins.get(n) not in AUTHORITATIVE_INTENT_ORIGINS
                and instance.pinned_inputs.get(n) is not None
            )
            if derived:
                return result(
                    AssertionVerdict.NOT_ASSESSED,
                    "intent_input_not_authoritative",
                    f"Expected value(s) not from authorized intent: {', '.join(derived)}",
                )
        missing_inputs = sorted(
            n for n in main.referenced_inputs if instance.pinned_inputs.get(n) is None
        )
        baseline_refs = main.referenced_baseline | (
            transient.referenced_baseline if transient else frozenset()
        )
        missing_baseline = sorted(b for b in baseline_refs if b not in activation["baseline"])
        if missing_baseline:
            return result(
                AssertionVerdict.UNKNOWN,
                "missing_baseline",
                "Baseline state was not captured before execution: " + ", ".join(missing_baseline),
            )
        if missing_inputs:
            awaiting_event = all(
                (spec := self.contract.inputs.get(n)) is not None and spec.from_event is not None
                for n in missing_inputs
            )
            if awaiting_event and not ctx.final:
                return result(
                    AssertionVerdict.PENDING,
                    "awaiting_event_input",
                    f"Waiting for an observed event to supply: {', '.join(missing_inputs)}",
                )
            return result(
                AssertionVerdict.UNKNOWN,
                "missing_input",
                f"Input(s) not supplied: {', '.join(missing_inputs)}",
            )

        # Evidence prerequisites: authoritative absence > terminal unusable > waiting.
        states = [ev_status[p] for p in prereqs]
        absent = [s for s in states if s.state is _EvState.ABSENT]
        unusable = [s for s in states if s.state is _EvState.UNUSABLE]
        waiting = [s for s in states if s.state is _EvState.WAIT]
        if absent:
            if ctx.final and not ctx.past_deadline:
                return result(
                    AssertionVerdict.UNKNOWN,
                    "budget_exhausted_record_absent",
                    "No matching record yet; polling budget ended before the deadline.",
                )
            if ctx.final:
                return result(
                    AssertionVerdict.FAIL,
                    "expected_record_absent",
                    "A complete bounded search found no matching record by the deadline.",
                )
            return result(AssertionVerdict.PENDING, "awaiting_record")
        if unusable:
            return result(AssertionVerdict.UNKNOWN, unusable[0].reason, unusable[0].detail)
        if waiting:
            if ctx.final:
                return result(
                    AssertionVerdict.UNKNOWN,
                    waiting[0].reason,
                    "Evidence still insufficient when the budget/deadline ended.",
                )
            return result(AssertionVerdict.PENDING, waiting[0].reason)

        try:
            if transient is not None:
                t = transient.evaluate(activation)
                if t.outcome is EvalOutcome.TRUE:
                    if not ctx.final:
                        return result(AssertionVerdict.PENDING, "transient_state")
                    if self.contract.temporal.transient_at_deadline == "fail" and ctx.past_deadline:
                        return result(AssertionVerdict.FAIL, "deadline_missed_transient")
                    return result(AssertionVerdict.UNKNOWN, "deadline_exceeded_transient")
                if t.outcome not in (EvalOutcome.FALSE, EvalOutcome.MISSING):
                    return result(
                        AssertionVerdict.UNKNOWN, f"transient_{t.outcome.value}", t.detail
                    )
            r = main.evaluate(activation)
        except ActivationError as exc:
            return result(AssertionVerdict.UNKNOWN, "invalid_evidence_value", str(exc))
        mapping = {
            EvalOutcome.TRUE: (AssertionVerdict.PASS, "condition_met"),
            EvalOutcome.FALSE: (AssertionVerdict.FAIL, "condition_not_met"),
            EvalOutcome.MISSING: (AssertionVerdict.UNKNOWN, "missing_field"),
            EvalOutcome.TYPE_ERROR: (AssertionVerdict.UNKNOWN, "type_error"),
            EvalOutcome.NON_BOOLEAN: (AssertionVerdict.UNKNOWN, "non_boolean_result"),
            EvalOutcome.EVAL_ERROR: (AssertionVerdict.UNKNOWN, "eval_error"),
        }
        verdict, reason = mapping[r.outcome]
        return result(verdict, reason, r.detail)


# ---------------------------------------------------------------------- helpers

_EQ_RE = re.compile(
    r"^\s*(?P<left>evidence(?:\.[a-z0-9_]+)+)\s*==\s*"
    r"(?P<right>inputs\.[a-z0-9_]+|\"[^\"]*\"|'[^']*'|-?\d+|true|false)\s*$"
)


def _summaries(expression: str, activation: Mapping[str, Any]) -> tuple[Any, Any]:
    """Best-effort expected/observed values for simple ``evidence.x.y == <expected>`` checks."""
    m = _EQ_RE.match(expression)
    if not m:
        return None, None
    observed = _lookup(activation, m.group("left").split("."))
    right = m.group("right")
    expected: Any
    if right.startswith("inputs."):
        expected = _lookup(activation, right.split("."))
    elif right[0] in "\"'":
        expected = right[1:-1]
    elif right in ("true", "false"):
        expected = right == "true"
    else:
        expected = int(right)
    return _jsonable(expected), _jsonable(observed)


def _lookup(obj: Any, path: list[str]) -> Any:
    for part in path:
        if isinstance(obj, Mapping) and part in obj:
            obj = obj[part]
        else:
            return None
    return obj


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        from basecognition.canonical import format_timestamp

        return format_timestamp(value)
    if isinstance(value, str | int | bool) or value is None:
        return value
    return None


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        text = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            raise ValueError("timestamp input must be timezone-aware")
        return parsed
    raise ValueError(f"not a timestamp: {value!r}")


def _scope_summary(
    scope: Scope, status: OutcomeStatus, checks: list[AssertionResult], intent_ok: bool
) -> str:
    in_scope = [c for c in checks if c.scope is scope and c.required]
    if not in_scope:
        return f"No required {scope.value} checks are configured for this contract."
    if scope is Scope.INTENT and not intent_ok:
        return "Original intent was not supplied by an authorized caller; intent is unassessed."
    failed = [c.check_id for c in in_scope if c.verdict is AssertionVerdict.FAIL]
    if failed:
        return f"Failed: {', '.join(failed)}."
    if status is OutcomeStatus.VERIFIED:
        return f"All {len(in_scope)} required {scope.value} checks passed."
    unresolved = [
        f"{c.check_id} ({c.reason_code})"
        for c in in_scope
        if c.verdict is not AssertionVerdict.PASS
    ]
    return f"Unresolved: {', '.join(unresolved)}."
