"""Minimal adapter from OpenTelemetry-style spans (JSON) to BaseCognition tool events.

Accepts spans as dictionaries (e.g. exported OTLP/JSON flattened by a collector) and maps
tool-call spans to untrusted ``ToolEvent`` payloads. This is not a collector backend; spans are
context, never evidence, and never original intent.

Recognized attributes (first match wins):
* tool name: ``gen_ai.tool.name``, ``tool.name``, ``basecognition.operation``
* arguments: ``gen_ai.tool.call.arguments``, ``tool.arguments`` (JSON string or object)
* result hint: ``gen_ai.tool.call.result``, ``tool.result`` (JSON object only)
* provider: ``basecognition.provider``
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

_NAME_KEYS = ("gen_ai.tool.name", "tool.name", "basecognition.operation")
_ARGS_KEYS = ("gen_ai.tool.call.arguments", "tool.arguments")
_RESULT_KEYS = ("gen_ai.tool.call.result", "tool.result")


def _attrs(span: dict[str, Any]) -> dict[str, Any]:
    raw = span.get("attributes") or {}
    if isinstance(raw, list):  # OTLP/JSON key/value list
        out: dict[str, Any] = {}
        for kv in raw:
            value = kv.get("value") or {}
            out[str(kv.get("key"))] = (
                next(iter(value.values()), None) if isinstance(value, dict) else value
            )
        return out
    return dict(raw)


def _json_obj(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _time(span: dict[str, Any]) -> str | None:
    nanos = span.get("startTimeUnixNano") or span.get("start_time_unix_nano")
    if nanos is None:
        return None
    try:
        return datetime.fromtimestamp(int(nanos) / 1e9, tz=UTC).isoformat()
    except (TypeError, ValueError):
        return None


def events_from_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events = []
    for span in spans:
        attrs = _attrs(span)
        name = next((attrs[k] for k in _NAME_KEYS if attrs.get(k)), None)
        if not isinstance(name, str):
            continue  # not a tool-call span
        span_id = str(span.get("spanId") or span.get("span_id") or "")
        if not span_id:
            continue
        event: dict[str, Any] = {
            "event_id": f"otel-{span_id}"[:128],
            "operation": name,
            "arguments": next((a for a in (_json_obj(attrs.get(k)) for k in _ARGS_KEYS) if a), {}),
            "origin": "otel",
        }
        hint = next((r for r in (_json_obj(attrs.get(k)) for k in _RESULT_KEYS) if r), None)
        if hint:
            event["result_hint"] = hint
        if isinstance(attrs.get("basecognition.provider"), str):
            event["provider_id"] = attrs["basecognition.provider"]
        when = _time(span)
        if when:
            event["event_time"] = when
        events.append(event)
    return events
