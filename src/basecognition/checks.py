"""The four comparisons, plus policy and tenant checks, for one action.

Verdicts come only from deterministic comparisons against the record. A tool's own
"success" is never evidence.
"""

from enum import StrEnum
from typing import Any

import celpy
from celpy.adapter import json_to_cel
from pydantic import BaseModel, Field

from basecognition.rules import Rule


class Status(StrEnum):
    CONFIRMED = "confirmed"
    FAILED = "failed"
    PENDING = "pending"
    UNVERIFIABLE = "unverifiable"


class Action(BaseModel):
    tool: str
    args: dict[str, Any]
    result: Any = None
    error: str | None = None


class Read(BaseModel):
    """One read of the source system. `record` is None when nothing was found."""

    record: dict[str, Any] | None = None
    property_id: str | None = None
    error: str | None = None
    source: str = "customer_read"
    """Where the evidence came from: customer_read, own_connector or browser."""


class Verdict(BaseModel):
    status: Status
    intent_vs_execution: bool | None = None
    intent_vs_outcome: bool | None = None
    execution_vs_outcome: bool | None = None
    claim_vs_outcome: bool | None = None
    policy_failures: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class RuleError(Exception):
    pass


_env = celpy.Environment()


def _eval(expression: str, names: dict[str, Any]) -> bool:
    try:
        program = _env.program(_env.compile(expression))
        value = program.evaluate({name: json_to_cel(v) for name, v in names.items()})
    except Exception as exc:  # CEL raises several unrelated error types
        raise RuleError(f"{expression!r}: {exc}") from exc
    if not isinstance(value, celpy.celtypes.BoolType):
        raise RuleError(f"{expression!r} did not return a boolean")
    return bool(value)


def _stated(value: Any) -> Any:
    """Drop nulls: in an ask, null means the customer didn't state it."""
    if isinstance(value, dict):
        return {k: _stated(v) for k, v in value.items() if v is not None}
    return value


def evaluate(
    rule: Rule,
    action: Action,
    read: Read,
    *,
    asked: dict[str, Any] | None = None,
    said_done: bool | None = None,
    expected_property: str | None = None,
    tenant: dict[str, Any] | None = None,
    final: bool = True,
) -> Verdict:
    """Compare what was asked, what the agent did, what the record shows and what it said.

    `final` is False while rechecks remain: a missing or behind record is then pending,
    not failed.
    """
    if read.error:
        return Verdict(status=Status.UNVERIFIABLE, reasons=["read_failed"])
    if expected_property is not None and read.property_id != expected_property:
        return Verdict(status=Status.UNVERIFIABLE, reasons=["wrong_property"])

    asked = _stated(asked) if asked else None
    names = {
        "asked": asked or {},
        "action": action.model_dump(),
        "record": read.record or {},
        "tenant": tenant or {},
    }
    try:
        execution = _eval(rule.execution, names) if asked and rule.execution else None
        applied = _eval(rule.applied, names) if read.record is not None else False
        if asked and rule.outcome:
            outcome: bool | None = _eval(rule.outcome, names) if read.record is not None else False
        else:
            outcome = None
        policy_failures = [p.id for p in rule.policy if not _eval(p.check, names)]
    except RuleError:
        return Verdict(status=Status.UNVERIFIABLE, reasons=["rule_error"])

    happened = applied and outcome is not False
    statement = happened if said_done else None

    if not final and not applied:
        return Verdict(
            status=Status.PENDING,
            intent_vs_execution=execution,
            reasons=["record_not_found" if read.record is None else "record_behind"],
        )

    reasons = []
    if execution is False:
        reasons.append("wrong_action")
    if read.record is None:
        reasons.append("record_not_found")
    elif applied is False:
        reasons.append("not_applied")
    if outcome is False and read.record is not None:
        reasons.append("outcome_mismatch")
    if statement is False:
        reasons.append("said_done_not_done")
    reasons += [f"policy:{p}" for p in policy_failures]

    return Verdict(
        status=Status.FAILED if reasons else Status.CONFIRMED,
        intent_vs_execution=execution,
        intent_vs_outcome=outcome,
        execution_vs_outcome=applied,
        claim_vs_outcome=statement,
        policy_failures=policy_failures,
        reasons=reasons,
    )
