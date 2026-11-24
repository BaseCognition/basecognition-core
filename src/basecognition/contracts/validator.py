"""Static contract validation and linting (§4.5).

Static validation is distinct from fixture validation and from explicit approval: passing here
only means the contract is well-formed, bounded and not obviously vacuous.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from basecognition.engine.expressions import ExpressionError, compile_expression
from basecognition.evidence.provider import ProviderRegistry
from basecognition.models.common import ClaimType, Scope
from basecognition.models.contract import CompositeContract, ContractTemplate

_TAUTOLOGY_RE = re.compile(r"^\s*(true|!\s*false|(\d+)\s*==\s*\2|(['\"])(.*)\3\s*==\s*\3\4\3)\s*$")


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_contract(
    contract: ContractTemplate | CompositeContract,
    providers: ProviderRegistry | None = None,
) -> ValidationReport:
    report = ValidationReport()
    if isinstance(contract, CompositeContract):
        return report  # child resolution is checked against the registry at registration
    used_evidence: set[str] = set()
    used_inputs: set[str] = set()
    for a in contract.assertions:
        for label, source in (
            ("expression", a.expression),
            ("transient_when", a.transient_when),
            ("observe", a.observe),
            ("expect", a.expect),
        ):
            if source is None:
                continue
            try:
                compiled = compile_expression(source)
            except ExpressionError as exc:
                report.errors.append(f"assertion {a.id} {label}: {exc}")
                continue
            unknown_inputs = compiled.referenced_inputs - set(contract.inputs)
            if unknown_inputs:
                report.errors.append(
                    f"assertion {a.id} {label} references undeclared inputs "
                    f"{sorted(unknown_inputs)}"
                )
            baseline_ids = {e.id for e in contract.evidence if e.baseline}
            bad_baseline = compiled.referenced_baseline - baseline_ids
            if bad_baseline:
                report.errors.append(
                    f"assertion {a.id} {label} references baseline {sorted(bad_baseline)} "
                    "that is not a baseline evidence spec"
                )
            used_evidence |= compiled.referenced_baseline
            unknown_ev = compiled.referenced_evidence - {e.id for e in contract.evidence}
            if unknown_ev:
                report.errors.append(
                    f"assertion {a.id} {label} references undeclared evidence {sorted(unknown_ev)}"
                )
            missing_req = compiled.referenced_evidence - set(a.requires)
            if label == "expression" and missing_req:
                report.warnings.append(
                    f"assertion {a.id} uses evidence {sorted(missing_req)} not listed in requires "
                    "(it is treated as a prerequisite anyway)"
                )
            used_evidence |= compiled.referenced_evidence | set(a.requires)
            used_inputs |= compiled.referenced_inputs
            if label == "expression" and (
                _TAUTOLOGY_RE.match(source)
                or not (compiled.referenced_evidence or compiled.referenced_baseline)
            ):
                report.errors.append(
                    f"assertion {a.id} does not depend on any evidence (tautology or "
                    "input-only check)"
                )
    for spec in contract.evidence:
        if spec.id not in used_evidence:
            report.warnings.append(f"evidence {spec.id} is collected but never checked")
        for binding in spec.parameters.values():
            name = getattr(binding, "input_name", lambda: None)()
            if name:
                used_inputs.add(name)
    if contract.correlation.task_key and contract.correlation.task_key.input_name():
        used_inputs.add(contract.correlation.task_key.input_name() or "")
    if contract.correlation.not_before and contract.correlation.not_before.input_name():
        used_inputs.add(contract.correlation.not_before.input_name() or "")
    for name in contract.inputs:
        if name not in used_inputs:
            report.warnings.append(f"input {name} is declared but never used")

    if contract.claim_type is ClaimType.EXECUTION_CORRELATED:
        if not any(e.correlation == "task_bound" or e.baseline for e in contract.evidence):
            report.errors.append(
                "execution_correlated claims need task_bound evidence or a baseline; time "
                "proximity or equal values alone do not establish causation"
            )
        if contract.correlation.task_key is None and not any(e.baseline for e in contract.evidence):
            report.errors.append("execution_correlated claims need correlation.task_key")
    if contract.correlation.require_task_link and contract.correlation.task_key is None:
        report.errors.append("require_task_link is set but correlation.task_key is missing")
    if contract.claim_type is ClaimType.STATE_TRANSITION and not any(
        e.baseline for e in contract.evidence
    ):
        report.warnings.append(
            "state_transition claim without baseline evidence: the transition must be proven by "
            "source audit/history evidence instead"
        )
    required_scopes = {a.scope for a in contract.assertions if a.required}
    if Scope.INTENT not in required_scopes:
        report.warnings.append(
            "no required intent-scope assertion: receipts can only verify action/policy scopes"
        )
    if not contract.limitations:
        report.warnings.append(
            "no limitations documented; state what the contract cannot establish"
        )
    if providers is not None:
        for spec in contract.evidence:
            provider = providers.get(spec.provider)
            if provider is None:
                report.errors.append(f"evidence {spec.id}: provider {spec.provider} unknown")
                continue
            manifest = provider.describe()
            if manifest.dynamic_operations:
                continue  # operations are admin-defined per connection; checked at collection
            op = manifest.operation(spec.operation)
            if op is None:
                report.errors.append(
                    f"evidence {spec.id}: {spec.provider} has no read operation {spec.operation}"
                )
            elif spec.correlation == "task_bound" and op.correlation != "task_bound":
                report.errors.append(
                    f"evidence {spec.id}: operation {spec.operation} cannot establish task "
                    "correlation"
                )
    return report
