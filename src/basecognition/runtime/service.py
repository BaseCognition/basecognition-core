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
from basecognition.models.contract import CompositeContract, ContractTemplate, RefBinding
from basecognition.models.evidence import EvidenceEnvelope
from basecognition.models.instance import ContractInstance
from basecognition.models.receipt import ContractRef, VerificationReceipt
from basecognition.models.task import IntentOrigin, PinnedChild, TaskContext, ToolEvent
from basecognition.receipts.generator import (
    EvaluatedOutcome,
    UnsupportedOutcome,
    build_receipt,
)
from basecognition.runtime.scheduling import next_attempt_at
from basecognition.security.roles import LOCAL_ADMIN, AuthorizationError, Principal
from basecognition.security.webhooks import WebhookRejected, WebhookSource
from basecognition.security.webhooks import event_row as webhook_event_row
from basecognition.security.webhooks import verify as verify_webhook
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


@dataclass(frozen=True)
class OutcomePlan:
    outcome_id: str
    entry: RegistryEntry
    task: TaskContext
    required: bool
    baseline_prefix: str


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
        webhook_sources: dict[str, WebhookSource] | None = None,
        model_adapter: Any = None,
    ) -> None:
        self.store = store
        self.registry = registry
        self.collector = collector
        self.clock = clock
        self.new_id = id_factory
        self.webhook_sources = webhook_sources or {}
        #: Optional model adapter (None unless AI features are explicitly enabled).
        self.model_adapter = model_adapter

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
        children: list[PinnedChild] = []
        if isinstance(template, CompositeContract):
            children = self._pin_children(template, validated, scopes, policy_refs)
            requested = scopes or sorted(
                {s for c in children for s in c.requested_scopes}, key=list(Scope).index
            )
        else:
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
            children=children,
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
        for plan in self._plans(task):
            if isinstance(plan.entry.contract, ContractTemplate) and any(
                spec.baseline for spec in plan.entry.contract.evidence
            ):
                await self._capture_baseline(plan)
        return task

    def _pin_children(
        self,
        composite: CompositeContract,
        intent: dict[str, Any] | None,
        scopes: list[Scope] | None,
        policy_refs: list[str] | None,
    ) -> list[PinnedChild]:
        pinned: list[PinnedChild] = []
        for child in composite.children:
            try:
                child_entry = self.registry.resolve_runnable(child.contract)
            except (UnsupportedOperation, RegistryError) as exc:
                raise ServiceError(f"unsupported child {child.outcome_id}: {exc}") from exc
            child_contract = child_entry.contract
            if not isinstance(child_contract, ContractTemplate):
                raise ServiceError("nested composites are not supported")
            child_intent: dict[str, Any] = {}
            for name, binding in child.inputs.items():
                if isinstance(binding, RefBinding):
                    src = binding.input_name()
                    value = (intent or {}).get(src) if src else None
                else:
                    value = binding.value
                if value is not None:
                    child_intent[name] = value
            try:
                checked = validate_intent(child_contract, child_intent) if intent else None
            except BindingError as exc:
                raise ServiceError(f"child {child.outcome_id}: {exc}") from exc
            pinned.append(
                PinnedChild(
                    outcome_id=child.outcome_id,
                    contract_ref=child_entry.ref,
                    contract_digest=child_entry.digest,
                    required=child.required,
                    intent=checked,
                    requested_scopes=scopes or self._default_scopes(child_contract, policy_refs),
                )
            )
        return pinned

    def _plans(self, task: TaskContext) -> list[OutcomePlan]:
        """Outcomes to verify: the single contract, or each pinned composite child."""
        if not task.children:
            return [OutcomePlan("primary", self._entry_for_task(task), task, True, "")]
        plans = []
        for child in task.children:
            entry = self.registry.get_ref(child.contract_ref)
            if entry.digest != child.contract_digest:
                raise ServiceError(f"child contract {child.contract_ref} changed after pinning")
            child_task = task.model_copy(
                update={
                    "contract_ref": child.contract_ref,
                    "contract_digest": child.contract_digest,
                    "intent": child.intent,
                    "requested_scopes": child.requested_scopes,
                    "children": [],
                }
            )
            plans.append(
                OutcomePlan(
                    child.outcome_id, entry, child_task, child.required, f"{child.outcome_id}/"
                )
            )
        return plans

    async def _capture_baseline(self, plan: OutcomePlan) -> None:
        """Capture pre-execution state for transition claims. Immutable once stored."""
        template = plan.entry.contract
        assert isinstance(template, ContractTemplate)
        now = self.clock()
        provisional = instantiate(
            template,
            plan.entry.digest,
            plan.task,
            [],
            instance_id=f"ci_baseline_{plan.task.task_id}_{plan.outcome_id}",
            outcome_id=plan.outcome_id,
            now=now,
        )
        envelopes = await self.collector.collect_baseline(template, provisional, now=now)
        for spec_id, env in envelopes.items():
            self.store.insert_baseline(
                plan.task.task_id,
                plan.baseline_prefix + spec_id,
                env.evidence_id,
                env.model_dump(mode="json"),
                env.collected_at,
            )

    def _baselines(
        self, task_id: str, prefix: str = ""
    ) -> tuple[dict[str, EvidenceEnvelope], dict[str, str]]:
        envs: dict[str, EvidenceEnvelope] = {}
        digests: dict[str, str] = {}
        for row in self.store.baselines_for_task(task_id):
            key = str(row["spec_id"])
            if row["envelope"] is None or not key.startswith(prefix) or (not prefix and "/" in key):
                continue
            env = EvidenceEnvelope.model_validate(row["envelope"])
            if digest(env.model_dump(mode="json")) != row["digest"]:
                raise ReplayError(f"baseline {key} failed digest check")
            envs[key.removeprefix(prefix)] = env
            digests[key.removeprefix(prefix)] = row["digest"]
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

    def ingest_webhook(
        self, source_id: str, headers: dict[str, str], body: bytes
    ) -> tuple[str, bool]:
        """Authenticate and store a webhook event. Returns (event_id, inserted).

        Raises ``WebhookRejected`` for unsigned, mis-signed, stale or malformed deliveries.
        """
        source = self.webhook_sources.get(source_id)
        if source is None:
            raise WebhookRejected("unknown webhook source")
        secret = self.collector.secrets.resolve(source.secret)
        if not secret:
            raise WebhookRejected("webhook secret not configured")
        now = self.clock()
        payload = verify_webhook(source, secret, headers, body, now)
        row = webhook_event_row(source, payload, body, now)
        return row["event_id"], self.store.insert_webhook_event(row)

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
        deadline = max(
            task.registered_at + self._deadline_after(plan.entry) for plan in self._plans(task)
        )
        return self.store.insert_run(
            self.new_id("run"), task.task_id, task.namespace, deadline, None, self.clock()
        )

    @staticmethod
    def _deadline_after(entry: RegistryEntry) -> timedelta:
        if isinstance(entry.contract, ContractTemplate):
            return parse_duration(entry.contract.temporal.deadline_after)
        return timedelta(hours=24)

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
        now = self.clock()
        attempt = self.store.begin_attempt(run_id, now)
        previous = self._latest_receipt_id(run_id)
        try:
            plans = self._plans(task)
            receipt = await self._evaluate_attempt(
                task, plans, run, attempt, now, force_final, previous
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
        templates = [
            p.entry.contract for p in plans if isinstance(p.entry.contract, ContractTemplate)
        ]
        if not receipt.final and templates:
            rate_limited = any(c.reason_code == "source_rate_limited" for c in receipt.checks)
            next_at = next_attempt_at(
                now=now,
                deadline=_parse_ts(str(run["deadline"])),
                poll_interval=min(parse_duration(t.temporal.poll_interval) for t in templates),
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
        plans: list[OutcomePlan],
        run: dict[str, Any],
        attempt: int,
        now: datetime,
        force_final: bool,
        previous: str | None,
    ) -> VerificationReceipt:
        run_id = str(run["run_id"])
        evaluated: list[EvaluatedOutcome] = []
        unsupported: list[UnsupportedOutcome] = []
        finals: list[bool] = []
        any_early_final = False
        any_deadline = False
        for plan in plans:
            entry = plan.entry
            contract = entry.contract
            if not isinstance(contract, ContractTemplate) or entry.status in (
                ContractStatus.REVOKED,
                ContractStatus.DRAFT,
                ContractStatus.VALIDATED,
            ):
                unsupported.append(
                    UnsupportedOutcome(
                        outcome_id=plan.outcome_id,
                        required=plan.required,
                        reason_code=f"contract_{entry.status.value}",
                        summary=f"{entry.ref} is {entry.status.value}; it cannot be used for "
                        "new runs.",
                        contract_ref=ContractRef(
                            id=entry.contract.id,
                            version=entry.contract.version,
                            digest=entry.digest,
                            status_at_run=entry.status.value,
                            claim_type=getattr(contract, "claim_type", None),
                        ),
                    )
                )
                finals.append(True)
                continue
            instance = self._instance_for_run(plan, contract, run_id, now)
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
            any_early_final = any_early_final or (final and not deadline_passed)
            any_deadline = any_deadline or deadline_passed
            ctx = EvaluationContext(now=now, final=final, deadline_passed=deadline_passed)
            baseline, baseline_digests = self._baselines(task.task_id, plan.baseline_prefix)
            evaluation = ContractEvaluator(contract).evaluate(instance, envelopes, ctx, baseline)
            finals.append(final or evaluation.status is not OutcomeStatus.PENDING)
            evaluated.append(
                EvaluatedOutcome(
                    evaluation=evaluation,
                    instance=instance,
                    contract_ref=ContractRef(
                        id=contract.id,
                        version=contract.version,
                        digest=entry.digest,
                        status_at_run=entry.status.value,
                        claim_type=contract.claim_type,
                    ),
                    required=plan.required,
                    limitations=tuple(contract.limitations),
                    envelopes={**envelopes, **{f"baseline:{k}": v for k, v in baseline.items()}},
                    evidence_digests={
                        **digests,
                        **{f"baseline:{k}": v for k, v in baseline_digests.items()},
                    },
                    evaluation_final=final,
                    deadline_passed=deadline_passed,
                )
            )
        extra = []
        if any_early_final:
            extra.append(
                "Evaluated before the contract deadline (forced final or polling budget "
                "exhausted); missing evidence is reported as inconclusive, not failure."
            )
        if task.children:
            parent = self._entry_for_task(task).contract
            extra.extend(parent.limitations)
        return build_receipt(
            receipt_id=self.new_id("vr"),
            run_id=run_id,
            task=task,
            evaluated=evaluated,
            unsupported=unsupported,
            evaluated_at=now,
            issued_at=self.clock(),
            attempt=attempt,
            final=all(finals),
            evaluation_final=all(finals),
            deadline_passed=any_deadline,
            previous_receipt_id=previous,
            extra_limitations=extra,
        )

    def _instance_for_run(
        self,
        plan: OutcomePlan,
        contract: ContractTemplate,
        run_id: str,
        now: datetime,
    ) -> ContractInstance:
        instance_id = f"ci_{run_id.removeprefix('run_')}_{plan.outcome_id}"
        stored = self.store.get_instance(instance_id)
        if stored is not None:
            return ContractInstance.model_validate(stored)
        instance = instantiate(
            contract,
            plan.entry.digest,
            plan.task,
            self.events(plan.task.task_id),
            instance_id=instance_id,
            outcome_id=plan.outcome_id,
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
                final=original.evaluation_final
                if outcome.evaluation_final is None
                else outcome.evaluation_final,
                deadline_passed=original.deadline_passed
                if outcome.deadline_passed is None
                else outcome.deadline_passed,
            )
            prefix = "" if outcome.outcome_id == "primary" else f"{outcome.outcome_id}/"
            baseline, baseline_digests = self._baselines(task.task_id, prefix)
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
                    evaluation_final=outcome.evaluation_final,
                    deadline_passed=outcome.deadline_passed,
                )
            )
        extra = [x for x in original.limitations if x.startswith("Evaluated before the contract")]
        if task.children:
            extra.extend(self._entry_for_task(task).contract.limitations)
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
