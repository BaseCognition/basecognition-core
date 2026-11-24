"""Immutable contract instances: a contract version bound to one task's typed inputs."""

from __future__ import annotations

from pydantic import Field

from basecognition.models.common import (
    AwareDatetime,
    IntentOriginKind,
    JSONValue,
    Scope,
    StrictModel,
)
from basecognition.models.task import IntentOrigin


class ContractInstance(StrictModel):
    instance_id: str
    task_id: str
    namespace: str = "default"
    outcome_id: str
    contract_id: str
    contract_version: str
    contract_digest: str
    pinned_inputs: dict[str, JSONValue]
    input_origins: dict[str, IntentOriginKind]
    missing_inputs: list[str] = Field(default_factory=list)
    requested_scopes: list[Scope]
    intent_origin: IntentOrigin | None
    #: Untrusted lookup hints (e.g. a resource id the agent's tool returned).
    correlation_hints: dict[str, str] = Field(default_factory=dict)
    #: Trusted task correlation key used by providers to bind evidence to this task.
    task_key: str | None = None
    policy_version: str | None = None
    baseline_ref: str | None = None
    created_at: AwareDatetime
    deadline: AwareDatetime
    #: Set when this instance supersedes an earlier one (corrections never mutate history).
    revision_of: str | None = None

    @property
    def contract_ref(self) -> str:
        return f"{self.contract_id}@{self.contract_version}"
