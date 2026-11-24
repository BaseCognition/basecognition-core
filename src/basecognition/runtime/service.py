"""The single application service used by the SDK, CLI, REST API and MCP server.

Responsibilities: register immutable task intent, ingest untrusted events, run bounded
verification attempts (collect → evaluate → receipt), persist everything, and replay receipts
from stored evidence. It never performs, retries or rolls back business actions.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from basecognition.canonical import digest
from basecognition.contracts.binding import BindingError, instantiate, validate_intent
from basecognition.contracts.registry import (
    ContractRegistry,
    RegistryEntry,
    RegistryError,
    UnsupportedOperation,
)
from basecognition.engine.evaluator import ContractEvaluator, EvaluationContext
from basecognition.evidence.collector import EvidenceCollector
from basecognition.models.common import (
    ContractStatus,
    IntentOriginKind,
    OutcomeStatus,
    Scope,
    parse_duration,
    utcnow,
)
from basecognition.models.contract import CompositeContract, ContractTemplate
from basecognition.models.evidence import EvidenceEnvelope
from basecognition.models.instance import ContractInstance
from basecognition.models.receipt import ContractRef, VerificationReceipt
from basecognition.models.task import IntentOrigin, TaskContext, ToolEvent
from basecognition.receipts.generator import (
    EvaluatedOutcome,
    UnsupportedOutcome,
    build_receipt,
)
from basecognition.runtime.scheduling import next_attempt_at
from basecognition.security.roles import LOCAL_ADMIN, AuthorizationError, Principal
from basecognition.storage.sqlite import SQLiteStore

Clock = Callable[[], datetime]


class ServiceError(ValueError):
    """A request could not be processed (bad input, unknown task, conflicts)."""


class NotFound(ServiceError):
    pass


class ReplayError(ServiceError):
    pass


@dataclass(frozen=True)
class ReplayResult:
    original: VerificationReceipt
    replayed: VerificationReceipt

    @property
    def matches(self) -> bool:
        return self.original.semantic_digest == self.replayed.semantic_digest


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _parse_ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def run_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    raise RuntimeError("use the async API inside a running event loop")


class VerificationService:
    def __init__(
        self,
        store: SQLiteStore,
        registry: ContractRegistry,
        collector: EvidenceCollector,
        *,
        clock: Clock = utcnow,
        id_factory: Callable[[str], str] = _new_id,
    ) -> None:
        self.store = store
        self.registry = registry
        self.collector = collector
        self.clock = clock
        self.new_id = id_factory

    # ================================================================ tasks

    def register_task(self, **kwargs: Any) -> TaskContext:
        """Sync wrapper around :meth:`aregister_task`."""
        return run_sync(self.aregister_task(**kwargs))

    async def aregister_task(
        self,
        *,
        task_id: str,
        contract: str | None = None,
        intent: dict[str, Any] | None = None,
        operation: str | None = None,
        scopes: list[Scope] | None = None,
        namespace: str = "default",
        principal: Principal = LOCAL_ADMIN,
        intent_origin: IntentOriginKind | None = None,
        supplied_by: str = "",
        policy_refs: list[str] | None = None,
        execution_id: str | None = None,
        trace_id: str | None = None,
        idempotency_key: str | None = None,
        original_request: str | None = None,
    ) -> TaskContext:
        """Register immutable expected intent before (or after) the external task executes."""
        principal.require_namespace(namespace)
        intent = dict(intent or {})
        op = operation or intent.pop("operation", None)
        if intent and not principal.can_assert_intent():
            raise AuthorizationError(
                "only an intent authority may register original intent; agents may register "
                "tasks without intent (post-hoc verification, intent unassessed)"
            )
        entry = self._resolve_contract(contract, op)
        template = entry.contract
        if isinstance(template, CompositeContract):
            raise ServiceError("composite registration is handled by register_composite_task")
        try:
            validated = validate_intent(template, intent) if intent else None
        except BindingError as exc:
            raise ServiceError(str(exc)) from exc
        origin = None
        if validated:
            kind = intent_origin or IntentOriginKind.AUTHORIZED_STRUCTURED_REQUEST
            if kind in (IntentOriginKind.TOOL_CALL_DERIVED, IntentOriginKind.UNKNOWN):
                raise ServiceError("registered intent must have an authoritative or AI origin")
            origin = IntentOrigin(
                kind=kind,
                method="structured" if kind is not IntentOriginKind.AI_EXTRACTED else "model",
                supplied_by=supplied_by or principal.name,
            )
        requested = scopes or self._default_scopes(template, policy_refs)
        now = self.clock()
        task = TaskContext(
            task_id=task_id,
            execution_id=execution_id,
            trace_id=trace_id,
            namespace=namespace,
            registered_at=now,
            contract_ref=entry.ref,
            contract_digest=entry.digest,
            intent=validated,
            intent_origin=origin,
            original_request=original_request,
            requested_scopes=requested,
            policy_refs=policy_refs or [],
            idempotency_key=idempotency_key,
        )
        existing = self.store.get_task(task_id)
        if existing is not None:
            prior = TaskContext.model_validate(existing)
            principal.require_namespace(prior.namespace)
            same = prior.model_dump(exclude={"registered_at"}) == task.model_dump(
                exclude={"registered_at"}
            )
            if same:
                return prior
            raise ServiceError(
                f"task {task_id!r} already registered with different intent; "
                "registered intent is immutable"
            )
        self.store.insert_task(task_id, namespace, now, task.model_dump(mode="json"))
        if any(spec.baseline for spec in template.evidence):
            await self._capture_baseline(task, template, entry)
        return task

    async def _capture_baseline(
        self, task: TaskContext, template: ContractTemplate, entry: RegistryEntry
    ) -> None:
        """Capture pre-execution state for transition claims. Immutable once stored."""
        now = self.clock()
        provisional = instantiate(
            template,
            entry.digest,
            task,
            [],
            instance_id=f"ci_baseline_{task.task_id}",
            outcome_id="baseline",
            now=now,
        )
        envelopes = await self.collector.collect_baseline(template, provisional, now=now)
        for spec_id, env in envelopes.items():
            self.store.insert_baseline(
                task.task_id,
                spec_id,
                env.evidence_id,
                env.model_dump(mode="json"),
                env.collected_at,
            )

    def _baselines(self, task_id: str) -> tuple[dict[str, EvidenceEnvelope], dict[str, str]]:
        envs: dict[str, EvidenceEnvelope] = {}
        digests: dict[str, str] = {}
        for row in self.store.baselines_for_task(task_id):
            if row["envelope"] is None:
                continue
            env = EvidenceEnvelope.model_validate(row["envelope"])
            if digest(env.model_dump(mode="json")) != row["digest"]:
                raise ReplayError(f"baseline {row['spec_id']} failed digest check")
            envs[row["spec_id"]] = env
            digests[row["spec_id"]] = row["digest"]
        return envs, digests

    def _default_scopes(
        self, template: ContractTemplate, policy_refs: list[str] | None
    ) -> list[Scope]:
        """Scopes the contract can actually assess (required checks), policy only if refs given.

        Explicitly requesting a scope the contract cannot assess yields INCONCLUSIVE instead.
        """
        assessable = {a.scope for a in template.assertions if a.required}
        scopes: list[Scope] = [s for s in (Scope.ACTION, Scope.INTENT) if s in assessable]
        if policy_refs and Scope.POLICY in assessable:
            scopes.append(Scope.POLICY)
        return scopes or [Scope.INTENT]

    def _resolve_contract(self, contract: str | None, operation: str | None) -> RegistryEntry:
        try:
            if contract:
                return self.registry.resolve_runnable(contract)
            if operation and "." in operation:
                provider, op = operation.split(".", 1)
                return self.registry.resolve_alias(provider=provider, operation=op)
        except (UnsupportedOperation, RegistryError) as exc:
            raise ServiceError(f"unsupported: {exc}") from exc
        raise ServiceError("a pinned contract (id@version) or a trusted operation is required")

    def get_task(self, task_id: str, principal: Principal = LOCAL_ADMIN) -> TaskContext:
        raw = self.store.get_task(task_id)
        if raw is None:
            raise NotFound(f"unknown task {task_id!r}")
        task = TaskContext.model_validate(raw)
        principal.require_namespace(task.namespace)
        return task

    def ingest_event(
        self, task_id: str, event: dict[str, Any], principal: Principal = LOCAL_ADMIN
    ) -> tuple[ToolEvent, bool]:
        """Store an untrusted tool event. Returns (event, inserted); duplicates are ignored."""
        task = self.get_task(task_id, principal)
        payload = dict(event)
        if "operation" in payload and "operation_id" not in payload:
            payload["operation_id"] = payload.pop("operation")
        payload.setdefault("task_id", task.task_id)
        if payload["task_id"] != task.task_id:
            raise ServiceError("event task_id does not match")
        payload["received_at"] = self.clock()
        payload.setdefault(
            "origin", "agent" if not principal.is_admin() else payload.get("origin", "agent")
        )
        try:
            ev = ToolEvent.model_validate(payload)
        except ValueError as exc:
            raise ServiceError(f"invalid event: {exc}") from exc
        inserted = self.store.insert_event(
            task.task_id, ev.origin, ev.event_id, ev.received_at, ev.model_dump(mode="json")
        )
        return ev, inserted

    def events(self, task_id: str) -> list[ToolEvent]:
        return [ToolEvent.model_validate(e) for e in self.store.list_events(task_id)]

    # ================================================================ verification

    def verify(
        self, task_id: str, *, principal: Principal = LOCAL_ADMIN, force_final: bool = False
    ) -> VerificationReceipt:
        return run_sync(self.averify(task_id, principal=principal, force_final=force_final))

    async def averify(
        self, task_id: str, *, principal: Principal = LOCAL_ADMIN, force_final: bool = False
    ) -> VerificationReceipt:
        task = self.get_task(task_id, principal)
        run_id = self._active_run(task)
        return await self.run_attempt(run_id, force_final=force_final)

    def _active_run(self, task: TaskContext) -> str:
        for run in reversed(self.store.runs_for_task(task.task_id)):
            if run["state"] != "completed":
                return str(run["run_id"])
        entry = self._entry_for_task(task)
        deadline = task.registered_at + (
            parse_duration(entry.contract.temporal.deadline_after)
            if isinstance(entry.contract, ContractTemplate)
            else timedelta(hours=24)
        )
        return self.store.insert_run(
            self.new_id("run"), task.task_id, task.namespace, deadline, None, self.clock()
        )

    def _entry_for_task(self, task: TaskContext) -> RegistryEntry:
        if task.contract_ref is None:
            raise ServiceError("task has no pinned contract")
        entry = self.registry.get_ref(task.contract_ref)
        if entry.digest != task.contract_digest:
            raise ServiceError("registered contract content changed after pinning")
        return entry

    async def run_attempt(self, run_id: str, *, force_final: bool = False) -> VerificationReceipt:
        run = self.store.get_run(run_id)
        if run is None:
            raise NotFound(f"unknown run {run_id!r}")
        task = self.get_task(str(run["task_id"]))
        entry = self._entry_for_task(task)
        now = self.clock()
        attempt = self.store.begin_attempt(run_id, now)
        previous = self._latest_receipt_id(run_id)
        try:
            receipt = await self._evaluate_attempt(
                task, entry, run, attempt, now, force_final, previous
            )
        except Exception as exc:
            self.store.finish_attempt(
                run_id,
                attempt,
                "error",
                self.clock(),
                final=False,
                next_attempt_at=now + timedelta(seconds=30),
                receipt_id=None,
                error=type(exc).__name__,
            )
            raise
        next_at = None
        if not receipt.final and isinstance(entry.contract, ContractTemplate):
            rate_limited = any(c.reason_code == "source_rate_limited" for c in receipt.checks)
            next_at = next_attempt_at(
                now=now,
                deadline=_parse_ts(str(run["deadline"])),
                poll_interval=parse_duration(entry.contract.temporal.poll_interval),
                attempt=attempt,
                run_id=run_id,
                rate_limited=rate_limited,
            )
        self.store.insert_receipt(receipt.model_dump(mode="json"))
        self.store.finish_attempt(
            run_id,
            attempt,
            receipt.status.value,
            self.clock(),
            final=receipt.final,
            next_attempt_at=next_at,
            receipt_id=receipt.receipt_id,
        )
        return receipt

    def _latest_receipt_id(self, run_id: str) -> str | None:
        run = self.store.get_run(run_id)
        return str(run["latest_receipt_id"]) if run and run["latest_receipt_id"] else None

    async def _evaluate_attempt(
        self,
        task: TaskContext,
        entry: RegistryEntry,
        run: dict[str, Any],
        attempt: int,
        now: datetime,
        force_final: bool,
        previous: str | None,
    ) -> VerificationReceipt:
        run_id = str(run["run_id"])
        contract = entry.contract
        if not isinstance(contract, ContractTemplate):
            raise ServiceError("composite verification is not available in this build yet")
        if entry.status in (ContractStatus.REVOKED, ContractStatus.DRAFT, ContractStatus.VALIDATED):
            ref = ContractRef(
                id=contract.id,
                version=contract.version,
                digest=entry.digest,
                status_at_run=entry.status.value,
                claim_type=contract.claim_type,
            )
            unsupported = UnsupportedOutcome(
                outcome_id="primary",
                required=True,
                reason_code=f"contract_{entry.status.value}",
                summary=f"{entry.ref} is {entry.status.value}; it cannot be used for new runs.",
                contract_ref=ref,
            )
            return build_receipt(
                receipt_id=self.new_id("vr"),
                run_id=run_id,
                task=task,
                evaluated=[],
                unsupported=[unsupported],
                evaluated_at=now,
                issued_at=self.clock(),
                attempt=attempt,
                final=True,
                previous_receipt_id=previous,
            )
        instance = self._instance_for_run(task, contract, entry, run_id, now)
        envelopes = await self.collector.collect(
            contract, instance, run_id=run_id, attempt=attempt, now=now
        )
        digests: dict[str, str] = {}
        for spec_id, env in envelopes.items():
            digests[spec_id] = self.store.insert_evidence(
                env.evidence_id,
                run_id,
                attempt,
                spec_id,
                instance.instance_id,
                env.model_dump(mode="json"),
                env.collected_at,
            )
        deadline_passed = now >= instance.deadline
        budget_exhausted = attempt >= contract.temporal.max_attempts
        final = force_final or deadline_passed or budget_exhausted
        ctx = EvaluationContext(now=now, final=final, deadline_passed=deadline_passed)
        baseline, baseline_digests = self._baselines(task.task_id)
        evaluation = ContractEvaluator(contract).evaluate(instance, envelopes, ctx, baseline)
        is_final = final or evaluation.status is not OutcomeStatus.PENDING
        extra = []
        if final and not deadline_passed:
            extra.append(
                "Evaluated before the contract deadline (forced final or polling budget "
                "exhausted); missing evidence is reported as inconclusive, not failure."
            )
        ref = ContractRef(
            id=contract.id,
            version=contract.version,
            digest=entry.digest,
            status_at_run=entry.status.value,
            claim_type=contract.claim_type,
        )
        evaluated = EvaluatedOutcome(
            evaluation=evaluation,
            instance=instance,
            contract_ref=ref,
            required=True,
            limitations=tuple(contract.limitations),
            envelopes={**envelopes, **{f"baseline:{k}": v for k, v in baseline.items()}},
            evidence_digests={
                **digests,
                **{f"baseline:{k}": v for k, v in baseline_digests.items()},
            },
        )
        return build_receipt(
            receipt_id=self.new_id("vr"),
            run_id=run_id,
            task=task,
            evaluated=[evaluated],
            unsupported=[],
            evaluated_at=now,
            issued_at=self.clock(),
            attempt=attempt,
            final=is_final,
            evaluation_final=final,
            deadline_passed=deadline_passed,
            previous_receipt_id=previous,
            extra_limitations=extra,
        )

    def _instance_for_run(
        self,
        task: TaskContext,
        contract: ContractTemplate,
        entry: RegistryEntry,
        run_id: str,
        now: datetime,
    ) -> ContractInstance:
        instance_id = f"ci_{run_id.removeprefix('run_')}_primary"
        stored = self.store.get_instance(instance_id)
        if stored is not None:
            return ContractInstance.model_validate(stored)
        instance = instantiate(
            contract,
            entry.digest,
            task,
            self.events(task.task_id),
            instance_id=instance_id,
            outcome_id="primary",
            now=now,
        )
        self.store.insert_instance(instance.model_dump(mode="json"))
        return instance

    # ================================================================ contract admin

    def transition_contract(
        self, ref: str, to: ContractStatus, *, principal: Principal, reason: str = ""
    ) -> RegistryEntry:
        """Approve/deprecate/revoke a contract version. Admin only; never exposed to agents."""
        principal.require_admin()
        if to is ContractStatus.APPROVED:
            from basecognition.contracts.validator import validate_contract

            entry = self.registry.get_ref(ref)
            report = validate_contract(entry.contract, self.collector.providers)
            if not report.ok:
                raise ServiceError("contract failed validation: " + "; ".join(report.errors))
        try:
            return self.registry.transition(
                ref, to, actor=principal.name, reason=reason, now=self.clock()
            )
        except RegistryError as exc:
            raise ServiceError(str(exc)) from exc

    # ================================================================ receipts

    def get_receipt(
        self, receipt_id: str, principal: Principal = LOCAL_ADMIN
    ) -> VerificationReceipt:
        raw = self.store.get_receipt(receipt_id)
        if raw is None:
            raise NotFound(f"unknown receipt {receipt_id!r}")
        receipt = VerificationReceipt.model_validate(raw)
        principal.require_namespace(receipt.namespace)
        return receipt

    def receipts_for_task(
        self, task_id: str, principal: Principal = LOCAL_ADMIN
    ) -> list[VerificationReceipt]:
        self.get_task(task_id, principal)
        return [
            VerificationReceipt.model_validate(r) for r in self.store.receipts_for_task(task_id)
        ]

    def get_run(self, run_id: str, principal: Principal = LOCAL_ADMIN) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise NotFound(f"unknown run {run_id!r}")
        principal.require_namespace(str(run["namespace"]))
        return run

    def replay(self, receipt_id: str, principal: Principal = LOCAL_ADMIN) -> ReplayResult:
        """Re-evaluate a receipt from stored evidence only. Never contacts a source."""
        original = self.get_receipt(receipt_id, principal)
        task = self.get_task(original.task_id, principal)
        rows = self.store.evidence_for_attempt(original.run_id, original.attempt)
        if any(r["deleted"] for r in rows):
            raise ReplayError(
                "evidence for this receipt was deleted under retention policy; "
                "replay is not possible"
            )
        evaluated: list[EvaluatedOutcome] = []
        unsupported: list[UnsupportedOutcome] = []
        for outcome in original.outcomes:
            if outcome.instance_id is None or outcome.contract is None:
                unsupported.append(
                    UnsupportedOutcome(
                        outcome_id=outcome.outcome_id,
                        required=outcome.required,
                        reason_code=outcome.reason_codes[0]
                        if outcome.reason_codes
                        else "unsupported",
                        summary=outcome.summary,
                        contract_ref=outcome.contract,
                    )
                )
                continue
            raw_instance = self.store.get_instance(outcome.instance_id)
            if raw_instance is None:
                raise ReplayError("contract instance missing")
            instance = ContractInstance.model_validate(raw_instance)
            entry = self.registry.get(outcome.contract.id, outcome.contract.version)
            if entry.digest != outcome.contract.digest or entry.digest != instance.contract_digest:
                raise ReplayError("pinned contract digest no longer available")
            contract = entry.contract
            assert isinstance(contract, ContractTemplate)
            envelopes: dict[str, EvidenceEnvelope] = {}
            digests: dict[str, str] = {}
            for r in rows:
                if r["instance_id"] != instance.instance_id:
                    continue
                env = EvidenceEnvelope.model_validate(r["envelope"])
                if digest(env.model_dump(mode="json")) != r["digest"]:
                    raise ReplayError(f"stored evidence {r['evidence_id']} failed digest check")
                envelopes[r["spec_id"]] = env
                digests[r["spec_id"]] = r["digest"]
            ctx = EvaluationContext(
                now=original.evaluated_at,
                final=original.evaluation_final,
                deadline_passed=original.deadline_passed,
            )
            baseline, baseline_digests = self._baselines(task.task_id)
            evaluation = ContractEvaluator(contract).evaluate(instance, envelopes, ctx, baseline)
            evaluated.append(
                EvaluatedOutcome(
                    evaluation=evaluation,
                    instance=instance,
                    contract_ref=outcome.contract,
                    required=outcome.required,
                    limitations=tuple(contract.limitations),
                    envelopes={**envelopes, **{f"baseline:{k}": v for k, v in baseline.items()}},
                    evidence_digests={
                        **digests,
                        **{f"baseline:{k}": v for k, v in baseline_digests.items()},
                    },
                )
            )
        extra = [x for x in original.limitations if x.startswith("Evaluated before the contract")]
        replayed = build_receipt(
            receipt_id=self.new_id("vr"),
            run_id=original.run_id,
            task=task,
            evaluated=evaluated,
            unsupported=unsupported,
            evaluated_at=original.evaluated_at,
            issued_at=self.clock(),
            attempt=original.attempt,
            final=original.final,
            evaluation_final=original.evaluation_final,
            deadline_passed=original.deadline_passed,
            previous_receipt_id=original.previous_receipt_id,
            replay_of=original.receipt_id,
            extra_limitations=extra,
        )
        return ReplayResult(original=original, replayed=replayed)
