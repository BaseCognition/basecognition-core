"""Declarative contract models (contract schema v1, see docs/adr/0003)."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, model_validator

from basecognition.models.common import (
    CONTRACT_ID_PATTERN,
    IDENTIFIER_PATTERN,
    SEMVER_PATTERN,
    ClaimType,
    Duration,
    JSONValue,
    Scope,
    StrictModel,
)

InputType = Literal[
    "string", "integer", "boolean", "timestamp", "string_list", "integer_list", "object"
]

REF_PATTERN = r"^(inputs|task|evidence)\.[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
_INPUT_REF_RE = re.compile(r"^inputs\.([a-z][a-z0-9_]*)")


class InputSpec(StrictModel):
    """A typed contract input.

    ``origin`` says where the value comes from: ``intent`` values describe the original authorized
    request; ``action`` values describe what the agent attempted (taken from an observed tool
    event, so they are only ever used as expectations for action-scope checks).
    """

    type: InputType
    required: bool = True
    origin: Literal["intent", "action", "context"] = "intent"
    #: Dotted path into the matching tool event (``arguments.amount_minor``) for action inputs, and
    #: fallback derivation (labelled ``tool_call_derived``) for intent inputs when intent is absent.
    from_event: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
    minimum: int | None = None
    maximum: int | None = None
    enum: list[str] | None = None
    pattern: str | None = None
    max_length: int = Field(default=1024, ge=1, le=65536)
    description: str = ""


class RefBinding(StrictModel):
    ref: str = Field(pattern=REF_PATTERN)

    def input_name(self) -> str | None:
        match = _INPUT_REF_RE.match(self.ref)
        return match.group(1) if match else None

    def evidence_ref(self) -> tuple[str, list[str]] | None:
        """``evidence.<id>.<path...>`` → (id, path); a read of earlier, independent evidence."""
        parts = self.ref.split(".")
        if parts[0] != "evidence" or len(parts) < 3:
            return None
        return parts[1], parts[2:]


class ValueBinding(StrictModel):
    value: JSONValue


Binding = RefBinding | ValueBinding


class EvidenceSpec(StrictModel):
    id: str = Field(pattern=IDENTIFIER_PATTERN)
    provider: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    connection: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    operation: str = Field(pattern=IDENTIFIER_PATTERN)
    parameters: dict[str, Binding] = Field(default_factory=dict)
    required: bool = True
    #: The evidence is only usable when the provider establishes completeness of a bounded query.
    require_complete: bool = False
    #: Required correlation strength for this evidence to be usable at all.
    correlation: Literal["task_bound", "resource_bound", "none"] = "none"
    #: Collect once before execution as the baseline for transition claims.
    baseline: bool = False
    #: Reject evidence older than this relative to evaluation time.
    max_age: Duration | None = None
    description: str = ""


class AssertionSpec(StrictModel):
    id: str = Field(pattern=IDENTIFIER_PATTERN)
    scope: Scope
    required: bool = True
    requires: list[str] = Field(default_factory=list)
    expression: str = Field(min_length=1, max_length=4096)
    #: When true (and the deadline has not passed) the assertion is PENDING rather than evaluated.
    transient_when: str | None = Field(default=None, min_length=1, max_length=4096)
    #: Required only when all of these (optional) inputs are supplied; otherwise not applicable.
    applies_if_inputs: list[str] = Field(default_factory=list)
    #: Display-only expressions for the receipt's expected/observed summaries.
    observe: str | None = Field(default=None, min_length=1, max_length=4096)
    expect: str | None = Field(default=None, min_length=1, max_length=4096)
    description: str = ""


class CorrelationPolicy(StrictModel):
    require_task_link: bool = False
    #: Input holding the trusted task correlation key (e.g. a request id the merchant stamps on
    #: the source record). Providers match records against it; it is never taken from the agent.
    task_key: RefBinding | None = None
    #: Records whose source creation time is before this instant cannot satisfy the claim.
    not_before: RefBinding | None = None


class TemporalPolicy(StrictModel):
    deadline_after: Duration = "24h"
    poll_interval: Duration = "30s"
    max_attempts: int = Field(default=100, ge=1, le=10000)
    on_deadline: Literal["evaluate_available_evidence"] = "evaluate_available_evidence"
    #: What a still-transient condition becomes once the deadline passes.
    transient_at_deadline: Literal["inconclusive", "fail"] = "inconclusive"


class OperationAlias(StrictModel):
    """A trusted operation identity that resolves to this contract (never an agent-chosen name)."""

    provider: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    namespace: str = Field(default="default", pattern=r"^[a-z][a-z0-9_.-]*$")
    operation: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    schema_version: str = Field(default="1", pattern=r"^[A-Za-z0-9_.-]+$")


class ContractTemplate(StrictModel):
    schema_version: Literal[1]
    kind: Literal["contract"] = "contract"
    id: str = Field(pattern=CONTRACT_ID_PATTERN, max_length=128)
    version: str = Field(pattern=SEMVER_PATTERN)
    claim_type: ClaimType
    description: str = ""
    inputs: dict[str, InputSpec] = Field(default_factory=dict)
    evidence: list[EvidenceSpec] = Field(min_length=1, max_length=32)
    assertions: list[AssertionSpec] = Field(min_length=1, max_length=128)
    correlation: CorrelationPolicy = CorrelationPolicy()
    temporal: TemporalPolicy = TemporalPolicy()
    aliases: list[OperationAlias] = Field(default_factory=list)
    #: Operations whose (untrusted) events may feed from_event inputs, without resolving to this
    #: contract (avoids ambiguous alias resolution).
    event_aliases: list[OperationAlias] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    @model_validator(mode="after")
    def _check_references(self) -> ContractTemplate:
        for name in self.inputs:
            if not re.match(IDENTIFIER_PATTERN, name):
                raise ValueError(f"invalid input name {name!r}")
        evidence_ids = [e.id for e in self.evidence]
        _no_duplicates(evidence_ids, "evidence id")
        _no_duplicates([a.id for a in self.assertions], "assertion id")
        known_evidence = set(evidence_ids)
        for assertion in self.assertions:
            for name in assertion.applies_if_inputs:
                if name not in self.inputs:
                    raise ValueError(
                        f"assertion {assertion.id!r} applies_if_inputs references "
                        f"undeclared input {name!r}"
                    )
            for req in assertion.requires:
                if req not in known_evidence:
                    raise ValueError(
                        f"assertion {assertion.id!r} requires unknown evidence {req!r}"
                    )
        declared: set[str] = set()
        for spec in self.evidence:
            for pname, binding in spec.parameters.items():
                where = f"evidence {spec.id!r} parameter {pname!r}"
                self._check_binding(binding, where)
                if isinstance(binding, RefBinding) and binding.ref.startswith("evidence."):
                    dep = binding.evidence_ref()
                    if dep is None:
                        raise ValueError(f"{where}: evidence refs need evidence.<id>.<field>")
                    if dep[0] not in declared:
                        raise ValueError(f"{where}: may only reference earlier evidence")
                    dep_spec = next(e for e in self.evidence if e.id == dep[0])
                    if dep_spec.baseline != spec.baseline:
                        raise ValueError(f"{where}: cannot mix baseline and current evidence")
            declared.add(spec.id)
        if self.correlation.not_before is not None:
            self._check_binding(self.correlation.not_before, "correlation.not_before")
        if self.correlation.task_key is not None:
            self._check_binding(self.correlation.task_key, "correlation.task_key")
            key_input = self.correlation.task_key.input_name()
            if key_input is not None and self.inputs[key_input].origin == "action":
                raise ValueError("correlation.task_key must not come from an action input")
        return self

    def _check_binding(self, binding: Binding, where: str) -> None:
        if isinstance(binding, RefBinding):
            name = binding.input_name()
            if name is not None and name not in self.inputs:
                raise ValueError(f"{where} references undeclared input {name!r}")


class CompositeChild(StrictModel):
    outcome_id: str = Field(pattern=IDENTIFIER_PATTERN)
    contract: str = Field(pattern=r"^[a-z][a-z0-9_.]*@\d+\.\d+\.\d+$")
    required: bool = True
    inputs: dict[str, Binding] = Field(default_factory=dict)
    description: str = ""


class CompositeContract(StrictModel):
    """A parent task with independent child outcomes; no DAG or orchestration semantics."""

    schema_version: Literal[1]
    kind: Literal["composite"]
    id: str = Field(pattern=CONTRACT_ID_PATTERN, max_length=128)
    version: str = Field(pattern=SEMVER_PATTERN)
    description: str = ""
    inputs: dict[str, InputSpec] = Field(default_factory=dict)
    children: list[CompositeChild] = Field(min_length=1, max_length=32)
    limitations: list[str] = Field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    @model_validator(mode="after")
    def _check(self) -> CompositeContract:
        _no_duplicates([c.outcome_id for c in self.children], "child outcome_id")
        for child in self.children:
            for name, binding in child.inputs.items():
                if isinstance(binding, RefBinding):
                    ref_input = binding.input_name()
                    if ref_input is not None and ref_input not in self.inputs:
                        raise ValueError(
                            f"child {child.outcome_id!r} input {name!r} references undeclared "
                            f"composite input {ref_input!r}"
                        )
        return self


AnyContract = Annotated[ContractTemplate | CompositeContract, Field(discriminator="kind")]


def _no_duplicates(values: list[str], what: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {what} {value!r}")
        seen.add(value)
