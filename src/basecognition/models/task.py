"""Task context, tool events and expected outcomes."""

from __future__ import annotations

from pydantic import Field

from basecognition.models.common import (
    SCHEMA_VERSION,
    AwareDatetime,
    IntentOriginKind,
    JSONValue,
    Scope,
    StrictModel,
)

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"


class IntentOrigin(StrictModel):
    kind: IntentOriginKind
    method: str = "structured"
    #: Who supplied it (e.g. ``caller:support-portal``); free text, informational.
    supplied_by: str = ""
    model_id: str | None = None
    prompt_version: str | None = None


class ToolEvent(StrictModel):
    """An observed agent tool call. Always untrusted execution context, never evidence."""

    event_id: str = Field(pattern=ID_PATTERN)
    task_id: str = Field(pattern=ID_PATTERN)
    provider_id: str | None = None
    operation_id: str = Field(max_length=256)
    schema_version: str | None = None
    arguments: dict[str, JSONValue] = Field(default_factory=dict)
    #: The tool's reported result (lookup hints only).
    result_hint: dict[str, JSONValue] | None = None
    claimed_status: str | None = Field(default=None, max_length=64)
    event_time: AwareDatetime | None = None
    received_at: AwareDatetime
    origin: str = "agent"


class PinnedChild(StrictModel):
    """A composite child outcome pinned at registration (contract version, digest, intent)."""

    outcome_id: str
    contract_ref: str
    contract_digest: str
    required: bool = True
    intent: dict[str, JSONValue] | None = None
    requested_scopes: list[Scope]


class TaskContext(StrictModel):
    schema_version: int = SCHEMA_VERSION
    task_id: str = Field(pattern=ID_PATTERN)
    execution_id: str | None = Field(default=None, pattern=ID_PATTERN)
    parent_task_id: str | None = Field(default=None, pattern=ID_PATTERN)
    trace_id: str | None = Field(default=None, max_length=128)
    namespace: str = Field(default="default", pattern=r"^[a-z][a-z0-9_-]{0,62}$")
    registered_at: AwareDatetime
    #: Contract reference ``id@version`` pinned at registration.
    contract_ref: str | None = None
    #: Digest of the pinned contract version; later registry changes never alter this task.
    contract_digest: str | None = None
    #: Structured expected values for intent-origin inputs (immutable once registered).
    intent: dict[str, JSONValue] | None = None
    intent_origin: IntentOrigin | None = None
    #: Free-text original request, stored only if configured (default: not stored).
    original_request: str | None = Field(default=None, max_length=20000)
    requested_scopes: list[Scope] = Field(default_factory=lambda: [Scope.ACTION, Scope.INTENT])
    policy_refs: list[str] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=128)
    #: Composite tasks: pinned child outcomes (empty for single-contract tasks).
    children: list[PinnedChild] = Field(default_factory=list)

    @property
    def id(self) -> str:
        return self.task_id


class ExpectedOutcome(StrictModel):
    outcome_id: str
    contract_ref: str | None
    operation_id: str | None = None
    expected_inputs: dict[str, JSONValue] = Field(default_factory=dict)
    #: Origin of each expected input value.
    input_origins: dict[str, IntentOriginKind] = Field(default_factory=dict)
    origin: IntentOrigin
    required: bool = True
    scope: list[Scope] = Field(default_factory=lambda: [Scope.ACTION, Scope.INTENT])
    missing_fields: list[str] = Field(default_factory=list)
    ambiguity: list[str] = Field(default_factory=list)
