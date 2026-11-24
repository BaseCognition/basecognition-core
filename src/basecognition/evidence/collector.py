"""Evidence planning and collection (§4.7).

Turns a contract's evidence specs into calls to authorized read-only provider operations. Never
raises for source problems: every failure becomes an evidence envelope with a typed error, so the
engine can decide PENDING vs INCONCLUSIVE. Agent tool output is never used as evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import httpx

from basecognition.evidence.provider import (
    CollectionContext,
    ConnectionConfig,
    ProviderError,
    ProviderRegistry,
)
from basecognition.models.common import EvidenceErrorCode
from basecognition.models.contract import ContractTemplate, EvidenceSpec, RefBinding
from basecognition.models.evidence import (
    EvidenceEnvelope,
    EvidenceError,
    EvidenceRequest,
    Provenance,
)
from basecognition.models.instance import ContractInstance
from basecognition.providers.base import request_digest
from basecognition.security.secrets import SecretResolver, redact

COLLECTION_TIMEOUT_SECONDS = 30.0


def _evidence_deps(spec: EvidenceSpec) -> list[str]:
    deps = []
    for binding in spec.parameters.values():
        if isinstance(binding, RefBinding):
            dep = binding.evidence_ref()
            if dep is not None:
                deps.append(dep[0])
    return deps


def evidence_id_for(run_id: str, attempt: int, instance_id: str, spec_id: str) -> str:
    h = hashlib.sha256(f"{run_id}|{attempt}|{instance_id}|{spec_id}".encode()).hexdigest()
    return f"ev_{h[:24]}"


class EvidenceCollector:
    def __init__(
        self,
        providers: ProviderRegistry,
        connections: Mapping[str, ConnectionConfig],
        secrets: SecretResolver,
        transports: Callable[[str], httpx.AsyncBaseTransport | None] = lambda _n: None,
    ) -> None:
        self.providers = providers
        self.connections = connections
        self.secrets = secrets
        self.transports = transports

    async def collect(
        self,
        contract: ContractTemplate,
        instance: ContractInstance,
        *,
        run_id: str,
        attempt: int,
        now: datetime,
    ) -> dict[str, EvidenceEnvelope]:
        specs = [s for s in contract.evidence if not s.baseline]
        return await self._collect_levels(contract, instance, specs, run_id, attempt, now)

    async def _collect_levels(
        self,
        contract: ContractTemplate,
        instance: ContractInstance,
        specs: list[EvidenceSpec],
        run_id: str,
        attempt: int,
        now: datetime,
    ) -> dict[str, EvidenceEnvelope]:
        """Collect independent specs concurrently; chained specs after their dependencies."""
        level: dict[str, int] = {}
        for spec in specs:  # declaration order guarantees dependencies come first
            deps = [d for d in _evidence_deps(spec) if d in level]
            level[spec.id] = 1 + max((level[d] for d in deps), default=-1)
        results: dict[str, EvidenceEnvelope] = {}
        for lvl in sorted(set(level.values())):
            batch = [s for s in specs if level[s.id] == lvl]
            envs = await asyncio.gather(
                *(
                    self._collect_one(contract, instance, s, run_id, attempt, now, results)
                    for s in batch
                )
            )
            results.update({s.id: e for s, e in zip(batch, envs, strict=True)})
        return results

    async def collect_baseline(
        self, contract: ContractTemplate, instance: ContractInstance, *, now: datetime
    ) -> dict[str, EvidenceEnvelope]:
        """Collect baseline (pre-execution) evidence for transition claims."""
        specs = [s for s in contract.evidence if s.baseline]
        return await self._collect_levels(contract, instance, specs, "baseline", 0, now)

    async def _collect_one(
        self,
        contract: ContractTemplate,
        instance: ContractInstance,
        spec: EvidenceSpec,
        run_id: str,
        attempt: int,
        now: datetime,
        prior: dict[str, EvidenceEnvelope] | None = None,
    ) -> EvidenceEnvelope:
        ev_id = evidence_id_for(run_id, attempt, instance.instance_id, spec.id)
        try:
            params = self._bind(spec, instance, contract, prior or {})
        except ProviderError as exc:
            return self._failure(
                spec, ev_id, now, exc.code, str(exc), params={}, retriable=exc.retriable
            )
        request = EvidenceRequest(
            provider_id=spec.provider,
            connection_id=spec.connection,
            operation_id=spec.operation,
            typed_parameters=params,
            correlation_hints=dict(instance.correlation_hints),
            task_key=instance.task_key,
            not_before=self._not_before(contract, instance),
        )
        conn = self.connections.get(spec.connection)
        if conn is None:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.POLICY_DENIED,
                f"connection {spec.connection!r} is not configured",
                params,
            )
        if conn.provider_id != spec.provider:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.POLICY_DENIED,
                "connection belongs to a different provider",
                params,
            )
        if spec.operation not in conn.allowed_operations:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.POLICY_DENIED,
                f"operation {spec.operation!r} is not allowed on this connection",
                params,
            )
        provider = self.providers.get(spec.provider)
        if provider is None:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.POLICY_DENIED,
                f"provider {spec.provider!r} is not registered",
                params,
            )
        manifest = provider.describe()
        if manifest.operation(spec.operation) is None and not manifest.dynamic_operations:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.INVALID_REQUEST,
                f"provider does not support {spec.operation!r}",
                params,
            )
        ctx = CollectionContext(
            task_id=instance.task_id,
            namespace=instance.namespace,
            run_id=run_id,
            attempt=attempt,
            spec_id=spec.id,
            evidence_id=ev_id,
            now=now,
            deadline=instance.deadline,
            connection=conn,
            secrets=self.secrets,
            transports=self.transports,
        )
        try:
            env = await asyncio.wait_for(provider.collect(request, ctx), COLLECTION_TIMEOUT_SECONDS)
        except TimeoutError:
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.TIMEOUT,
                "evidence collection timed out",
                params,
                retriable=True,
            )
        except ProviderError as exc:
            return self._failure(
                spec, ev_id, now, exc.code, str(exc), params, retriable=exc.retriable
            )
        except Exception as exc:  # noqa: BLE001 - provider bugs must not crash verification
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.UNAVAILABLE,
                f"provider error: {type(exc).__name__}",
                params,
                retriable=True,
            )
        if (env.provider_id, env.connection_id, env.operation, env.spec_id, env.evidence_id) != (
            spec.provider,
            spec.connection,
            spec.operation,
            spec.id,
            ev_id,
        ):
            return self._failure(
                spec,
                ev_id,
                now,
                EvidenceErrorCode.SCHEMA_MISMATCH,
                "provider returned evidence for a different request",
                params,
            )
        return env

    @staticmethod
    def _bind(
        spec: EvidenceSpec,
        instance: ContractInstance,
        contract: ContractTemplate,
        prior: dict[str, EvidenceEnvelope],
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, binding in spec.parameters.items():
            if isinstance(binding, RefBinding) and binding.ref.startswith("evidence."):
                dep = binding.evidence_ref()
                assert dep is not None
                env = prior.get(dep[0])
                if env is None or not env.usable:
                    retriable = (
                        env is None
                        or env.error is None
                        or env.error.retriable
                        or (env.error.code is EvidenceErrorCode.NOT_FOUND)
                    )
                    raise ProviderError(
                        EvidenceErrorCode.INCOMPLETE
                        if retriable
                        else EvidenceErrorCode.INVALID_REQUEST,
                        f"depends on unavailable evidence {dep[0]!r}",
                        retriable=retriable,
                    )
                value: Any = env.data
                for part in dep[1]:
                    value = value.get(part) if isinstance(value, dict) else None
                if value is None or isinstance(value, dict | list | float):
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH,
                        f"evidence {binding.ref} is not a usable scalar",
                    )
                out[name] = value
                continue
            if isinstance(binding, RefBinding):
                root, _, rest = binding.ref.partition(".")
                if root == "inputs":
                    value = instance.pinned_inputs.get(rest)
                    input_spec = contract.inputs.get(rest)
                    if value is None and input_spec is not None and not input_spec.required:
                        continue  # optional input not supplied: omit the parameter
                elif root == "task" and rest == "task_id":
                    value = instance.task_id
                else:
                    value = None
                if value is None:
                    event_fed = (
                        root == "inputs"
                        and (spec_in := contract.inputs.get(rest)) is not None
                        and spec_in.from_event is not None
                    )
                    raise ProviderError(
                        EvidenceErrorCode.INCOMPLETE
                        if event_fed
                        else EvidenceErrorCode.INVALID_REQUEST,
                        f"parameter {name!r} has no bound value"
                        + (" yet (awaiting an observed event)" if event_fed else ""),
                        retriable=event_fed,
                    )
                out[name] = value
            else:
                out[name] = binding.value
        return out

    @staticmethod
    def _not_before(contract: ContractTemplate, instance: ContractInstance) -> datetime | None:
        b = contract.correlation.not_before
        if b is None or b.input_name() is None:
            return None
        raw = instance.pinned_inputs.get(b.input_name() or "")
        if not isinstance(raw, str):
            return None
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))

    def _failure(
        self,
        spec: EvidenceSpec,
        ev_id: str,
        now: datetime,
        code: EvidenceErrorCode,
        message: str,
        params: dict[str, Any],
        *,
        retriable: bool = False,
        fixture: bool | None = None,
    ) -> EvidenceEnvelope:
        if fixture is None:
            conn = self.connections.get(spec.connection)
            fixture = bool(conn is not None and conn.transport)
        req = EvidenceRequest(
            provider_id=spec.provider,
            connection_id=spec.connection,
            operation_id=spec.operation,
            typed_parameters=params,
        )
        return EvidenceEnvelope(
            evidence_id=ev_id,
            spec_id=spec.id,
            provider_id=spec.provider,
            connection_id=spec.connection,
            source_type=spec.provider,
            source_identity=None,
            operation=spec.operation,
            collected_at=now,
            data=None,
            error=EvidenceError(code=code, message=redact(message)[:2000], retriable=retriable),
            provenance=Provenance(
                provider_version="collector", request_digest=request_digest(req), fixture=fixture
            ),
        )
