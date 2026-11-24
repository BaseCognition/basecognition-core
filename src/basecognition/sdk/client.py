"""``BaseCognition``: the in-process Python SDK.

Uses the same application service as the CLI, REST API and MCP server. By default the SDK acts
as an *intent authority* (it is embedded in the application that owns the user's request);
pass ``role="agent"`` when embedding it in an executing agent, which then cannot register
authoritative intent.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from basecognition.app import build_service
from basecognition.config import Config, load_config
from basecognition.models.common import IntentOriginKind, Scope
from basecognition.models.receipt import VerificationReceipt
from basecognition.models.task import TaskContext, ToolEvent
from basecognition.runtime.service import ReplayResult, ServiceError, VerificationService
from basecognition.security.roles import Principal, Role


class BaseCognition:
    def __init__(
        self,
        config: str | Path | Config | None = None,
        *,
        service: VerificationService | None = None,
        role: str = "intent_authority",
        name: str = "python-sdk",
        namespaces: tuple[str, ...] = ("default",),
    ) -> None:
        if service is None:
            cfg = config if isinstance(config, Config) else load_config(config)
            service = build_service(cfg)
        self.service = service
        self.principal = Principal(name=name, role=Role(role), namespaces=frozenset(namespaces))

    # ------------------------------------------------------------------ tasks
    def register_task(
        self,
        task_id: str,
        *,
        intent: dict[str, Any] | str | None = None,
        contract: str | None = None,
        scopes: list[str] | None = None,
        namespace: str = "default",
        policy_refs: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> TaskContext:
        if isinstance(intent, str):
            return self._register_from_text(
                task_id, intent, contract, scopes, namespace, policy_refs
            )
        return self.service.register_task(
            task_id=task_id,
            contract=contract,
            intent=intent,
            scopes=[Scope(s) for s in scopes] if scopes else None,
            namespace=namespace,
            principal=self.principal,
            policy_refs=policy_refs,
            idempotency_key=idempotency_key,
            supplied_by=f"sdk:{self.principal.name}",
        )

    def _register_from_text(
        self,
        task_id: str,
        text: str,
        contract: str | None,
        scopes: list[str] | None,
        namespace: str,
        policy_refs: list[str] | None,
    ) -> TaskContext:
        from basecognition.intent.resolver import resolve_natural_language

        resolution = resolve_natural_language(self.service, text, contract=contract)
        if not resolution.resolved or resolution.contract is None:
            raise ServiceError(f"intent unresolved: {resolution.reason}")
        return self.service.register_task(
            task_id=task_id,
            contract=resolution.contract,
            intent=resolution.intent,
            scopes=[Scope(s) for s in scopes] if scopes else None,
            namespace=namespace,
            principal=self.principal,
            policy_refs=policy_refs,
            intent_origin=IntentOriginKind.AI_EXTRACTED,
            supplied_by=f"model:{resolution.model_id}",
        )

    def ingest_event(self, task_id: str, event: dict[str, Any]) -> ToolEvent:
        ev, _ = self.service.ingest_event(task_id, event, self.principal)
        return ev

    # ------------------------------------------------------------------ verification
    def verify(
        self,
        task_id: str | None = None,
        *,
        contract: str | None = None,
        inputs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        final: bool = False,
    ) -> VerificationReceipt:
        """Verify a registered task, or run a one-shot scoped verification.

        One-shot (``contract`` + ``inputs``) registers a fresh task post hoc. Its receipt notes
        that intent was supplied after execution and that correlation relies on the inputs.
        """
        if task_id is None:
            if contract is None or inputs is None:
                raise ServiceError("verify() needs a task_id, or contract and inputs")
            task_id = f"oneshot_{uuid.uuid4().hex[:16]}"
            self.service.register_task(
                task_id=task_id,
                contract=contract,
                intent=inputs,
                principal=self.principal,
                supplied_by=f"sdk-one-shot:{self.principal.name}",
            )
            for i, event in enumerate((context or {}).get("events", [])):
                self.service.ingest_event(
                    task_id, {"event_id": f"oneshot_{i}", **event}, self.principal
                )
        return self.service.verify(task_id, principal=self.principal, force_final=final)

    def get_receipt(self, receipt_id: str) -> VerificationReceipt:
        return self.service.get_receipt(receipt_id, self.principal)

    def replay(self, receipt_id: str) -> ReplayResult:
        return self.service.replay(receipt_id, self.principal)

    def list_contracts(self) -> list[dict[str, Any]]:
        return [
            {"ref": e.ref, "status": e.status.value, "digest": e.digest}
            for e in self.service.registry.entries()
        ]

    def get_contract(self, ref: str) -> dict[str, Any]:
        entry = self.service.registry.get_ref(ref)
        return {
            "ref": entry.ref,
            "status": entry.status.value,
            "digest": entry.digest,
            "contract": entry.contract.model_dump(mode="json"),
        }
