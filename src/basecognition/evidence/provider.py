"""Evidence provider SDK (§7).

Providers return facts, completeness and errors, never task verdicts. Every operation a provider
exposes must be declared read-only in its manifest. Third-party code providers are trusted code
and must be registered explicitly; nothing is auto-discovered or auto-installed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import Field

from basecognition.models.common import EvidenceErrorCode, StrictModel
from basecognition.models.evidence import EvidenceEnvelope, EvidenceRequest
from basecognition.security.secrets import SecretResolver


class OperationManifest(StrictModel):
    operation_id: str
    #: Only read-only operations may be declared. Anything else is rejected at registration.
    side_effects: Literal["none"] = "none"
    description: str = ""
    parameters: dict[str, str] = Field(default_factory=dict)
    output: str = ""
    paginated: bool = False
    establishes_completeness: bool = False
    correlation: Literal["task_bound", "resource_bound", "none"] = "none"


class ProviderManifest(StrictModel):
    provider_id: str
    version: str
    source_type: str
    description: str = ""
    api_version: str | None = None
    operations: list[OperationManifest]
    #: Minimum scopes / permissions the connection credential needs (documentation).
    permissions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    max_timeout_seconds: float = 30.0
    #: Operations defined per connection by an admin (e.g. approved SQL templates). The provider
    #: must reject any operation not configured on the connection.
    dynamic_operations: bool = False

    def operation(self, operation_id: str) -> OperationManifest | None:
        return next((o for o in self.operations if o.operation_id == operation_id), None)


class ConnectionConfig(StrictModel):
    """A configured, approved connection to a source. Holds secret *handles* only."""

    connection_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    provider_id: str
    base_url: str | None = None
    #: Expected authenticated account identity; evidence from another account is rejected.
    account_identity: str | None = None
    secret: str | None = Field(default=None, pattern=r"^env:[A-Z][A-Z0-9_]*$")
    allowed_operations: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)
    allow_private_network: bool = False
    #: ``fixture:<name>`` routes requests to an in-process fixture transport (offline demos/tests).
    transport: str | None = Field(default=None, pattern=r"^fixture:[a-z0-9_./-]+$")
    options: dict[str, Any] = Field(default_factory=dict)


class ProviderError(Exception):
    """Raised inside providers; converted to an EvidenceError on the envelope by the collector."""

    def __init__(self, code: EvidenceErrorCode, message: str, *, retriable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retriable = retriable


@dataclass
class CollectionContext:
    task_id: str
    namespace: str
    run_id: str
    attempt: int
    spec_id: str
    evidence_id: str
    now: datetime
    deadline: datetime
    connection: ConnectionConfig
    secrets: SecretResolver
    transports: Callable[[str], httpx.AsyncBaseTransport | None] = field(default=lambda _name: None)
    #: Free-form trace lines (redacted); stored with run attempts, never secrets.
    trace: list[str] = field(default_factory=list)


@runtime_checkable
class EvidenceProvider(Protocol):
    def describe(self) -> ProviderManifest: ...

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope: ...


class ProviderRegistry:
    """Explicit allowlist of provider implementations."""

    def __init__(self) -> None:
        self._providers: dict[str, EvidenceProvider] = {}

    def register(self, provider: EvidenceProvider) -> None:
        manifest = provider.describe()
        if manifest.provider_id in self._providers:
            raise ValueError(f"provider {manifest.provider_id!r} already registered")
        for op in manifest.operations:
            if op.side_effects != "none":  # pragma: no cover - enforced by the model too
                raise ValueError(f"operation {op.operation_id} is not read-only")
        self._providers[manifest.provider_id] = provider

    def get(self, provider_id: str) -> EvidenceProvider | None:
        return self._providers.get(provider_id)

    def manifests(self) -> list[ProviderManifest]:
        return [p.describe() for p in self._providers.values()]
