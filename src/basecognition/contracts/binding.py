"""Typed input validation and immutable contract instantiation (§4.6).

No string interpolation: values are type-checked against the contract's input specs and kept as
typed JSON. Action-origin inputs come only from observed (untrusted) tool events and are only used
as expectations for action-scope checks. Registered intent is never overwritten by events.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from basecognition.canonical import format_timestamp
from basecognition.models.common import IntentOriginKind, Scope, parse_duration
from basecognition.models.contract import CompositeContract, ContractTemplate, InputSpec
from basecognition.models.instance import ContractInstance
from basecognition.models.task import IntentOrigin, TaskContext, ToolEvent


class BindingError(ValueError):
    pass


def coerce_input(name: str, spec: InputSpec, value: Any) -> Any:
    """Validate one input value against its spec; return the normalized JSON value."""
    if value is None:
        return None
    t = spec.type
    if t == "string":
        if not isinstance(value, str):
            raise BindingError(f"input {name!r} must be a string")
        if len(value) > spec.max_length:
            raise BindingError(f"input {name!r} exceeds max_length")
        if spec.pattern is not None and not re.fullmatch(spec.pattern, value):
            raise BindingError(f"input {name!r} does not match the required pattern")
        if spec.enum is not None and value not in spec.enum:
            raise BindingError(f"input {name!r} must be one of {spec.enum}")
        return value
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise BindingError(f"input {name!r} must be an integer (money is integer minor units)")
        if spec.minimum is not None and value < spec.minimum:
            raise BindingError(f"input {name!r} is below minimum {spec.minimum}")
        if spec.maximum is not None and value > spec.maximum:
            raise BindingError(f"input {name!r} is above maximum {spec.maximum}")
        return value
    if t == "boolean":
        if not isinstance(value, bool):
            raise BindingError(f"input {name!r} must be a boolean")
        return value
    if t == "timestamp":
        return format_timestamp(_parse_timestamp(name, value))
    if t in ("string_list", "integer_list"):
        if not isinstance(value, list) or len(value) > 10000:
            raise BindingError(f"input {name!r} must be a list (max 10000 items)")
        item_spec = InputSpec(
            type="string" if t == "string_list" else "integer", max_length=spec.max_length
        )
        return [coerce_input(f"{name}[]", item_spec, v) for v in value]
    if t == "object":
        if not isinstance(value, dict) or len(value) > 200:
            raise BindingError(f"input {name!r} must be an object (max 200 keys)")
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or len(k) > 128:
                raise BindingError(f"input {name!r} has an invalid key")
            if isinstance(v, float):
                raise BindingError(f"input {name!r}.{k}: floats are not allowed; use integers")
            if not (v is None or isinstance(v, bool | int | str)):
                raise BindingError(f"input {name!r}.{k} must be a scalar")
            if isinstance(v, str) and len(v) > spec.max_length:
                raise BindingError(f"input {name!r}.{k} exceeds max_length")
            out[k] = v
        return out
    raise BindingError(f"unsupported input type {t}")  # pragma: no cover


def _parse_timestamp(name: str, value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BindingError(f"input {name!r} is not an RFC 3339 timestamp") from exc
    else:
        raise BindingError(f"input {name!r} must be a timestamp string")
    if parsed.tzinfo is None:
        raise BindingError(f"input {name!r} must include a timezone")
    return parsed


def validate_intent(
    contract: ContractTemplate | CompositeContract, intent: dict[str, Any]
) -> dict[str, Any]:
    """Validate a caller-supplied structured intent for registration."""
    out: dict[str, Any] = {}
    for key, value in intent.items():
        spec = contract.inputs.get(key)
        if spec is None:
            raise BindingError(f"intent field {key!r} is not an input of {contract.ref}")
        if spec.origin == "action":
            raise BindingError(
                f"{key!r} describes the attempted action; it is taken from observed tool events, "
                "not from registered intent"
            )
        out[key] = coerce_input(key, spec, value)
    return out


def _event_value(event: ToolEvent, path: str) -> Any:
    obj: Any = event.model_dump(mode="json")
    for part in path.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            return None
    return obj


def matching_events(contract: ContractTemplate, events: Sequence[ToolEvent]) -> list[ToolEvent]:
    """Events whose operation identity matches one of the contract's trusted aliases."""
    every = [*contract.aliases, *contract.event_aliases]
    ops = {(a.provider, a.operation) for a in every}
    names = {a.operation for a in every}
    out = []
    qualified = {f"{p}.{o}" for p, o in ops}
    for e in events:
        if e.provider_id is not None:
            if (e.provider_id, e.operation_id) in ops:
                out.append(e)
        elif e.operation_id in names or e.operation_id in qualified:
            out.append(e)
    return sorted(out, key=lambda e: (e.event_time or e.received_at, e.event_id))


def instantiate(
    contract: ContractTemplate,
    contract_digest: str,
    task: TaskContext,
    events: Sequence[ToolEvent],
    *,
    instance_id: str,
    outcome_id: str,
    now: datetime,
    requested_scopes: Sequence[Scope] | None = None,
    revision_of: str | None = None,
) -> ContractInstance:
    relevant = matching_events(contract, events)
    latest = relevant[-1] if relevant else None
    intent = task.intent or {}
    task_origin = task.intent_origin.kind if task.intent_origin else IntentOriginKind.UNKNOWN

    pinned: dict[str, Any] = {}
    origins: dict[str, IntentOriginKind] = {}
    missing: list[str] = []
    derived_any = False
    for name, spec in contract.inputs.items():
        value: Any = None
        origin = IntentOriginKind.UNKNOWN
        if spec.origin in ("intent", "context") and name in intent:
            value, origin = intent[name], task_origin
        elif spec.from_event and latest is not None:
            raw = _event_value(latest, spec.from_event)
            if raw is not None:
                try:
                    value = coerce_input(name, spec, raw)
                except BindingError:
                    value = None  # untrusted event values that fail typing are simply unusable
                if value is not None:
                    origin = IntentOriginKind.TOOL_CALL_DERIVED
                    derived_any = derived_any or spec.origin != "action"
        pinned[name] = value
        origins[name] = origin
        if value is None and spec.required:
            missing.append(name)

    if task.intent:
        intent_origin = task.intent_origin
    elif derived_any:
        intent_origin = IntentOrigin(
            kind=IntentOriginKind.TOOL_CALL_DERIVED,
            method="tool_call",
            supplied_by="observed_tool_event",
        )
    else:
        intent_origin = IntentOrigin(kind=IntentOriginKind.UNKNOWN, method="none")

    hints: dict[str, str] = {}
    if latest is not None and latest.result_hint:
        for k, v in latest.result_hint.items():
            if isinstance(v, str) and len(v) <= 256:
                hints[k] = v

    task_key = None
    key_binding = contract.correlation.task_key
    if key_binding is not None:
        key_name = key_binding.input_name()
        if key_name is not None and origins.get(key_name) is not IntentOriginKind.TOOL_CALL_DERIVED:
            raw_key = pinned.get(key_name)
            task_key = raw_key if isinstance(raw_key, str) else None

    deadline = task.registered_at + parse_duration(contract.temporal.deadline_after)
    return ContractInstance(
        instance_id=instance_id,
        task_id=task.task_id,
        namespace=task.namespace,
        outcome_id=outcome_id,
        contract_id=contract.id,
        contract_version=contract.version,
        contract_digest=contract_digest,
        pinned_inputs=pinned,
        input_origins=origins,
        missing_inputs=missing,
        requested_scopes=list(requested_scopes or task.requested_scopes),
        intent_origin=intent_origin,
        correlation_hints=hints,
        task_key=task_key,
        policy_version=task.policy_refs[0] if task.policy_refs else None,
        created_at=now,
        deadline=max(deadline, now + timedelta(seconds=0)),
        revision_of=revision_of,
    )
