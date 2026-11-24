"""Webhook authentication: HMAC signatures, timestamp tolerance, replay protection (§7.1).

Unsigned or invalid events are rejected and never become evidence. Events are evidence that a
source *reported* something; they are not finality proof unless a contract says so.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field

from basecognition.models.common import StrictModel
from basecognition.providers.generic.rest import dig

MAX_BODY_BYTES = 1024 * 1024


class WebhookSource(StrictModel):
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    namespace: str = "default"
    secret: str = Field(pattern=r"^env:[A-Z][A-Z0-9_]*$")
    #: ``timestamped``: header ``t=<unix>,v1=<hex>`` over ``"<t>.<body>"`` (Stripe-style).
    #: ``raw``: header ``sha256=<hex>`` over the body (GitHub-style; dedup is the replay guard).
    scheme: Literal["timestamped", "raw"] = "timestamped"
    signature_header: str = "x-signature"
    tolerance_seconds: int = Field(default=300, ge=1, le=3600)
    event_id_path: str = "id"
    event_type_path: str = "type"
    event_time_path: str | None = "created_at"
    task_key_path: str | None = None
    #: Minimized fields stored as evidence (name → dotted path). Raw bodies are not stored.
    fields: dict[str, str] = Field(default_factory=dict)


class WebhookRejected(ValueError):
    pass


def sign(secret: str, body: bytes, *, timestamp: int | None = None) -> str:
    """Helper for tests/fixtures: produce a valid signature header value."""
    if timestamp is None:
        mac = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return f"sha256={mac}"
    payload = f"{timestamp}.".encode() + body
    mac = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def verify(
    source: WebhookSource, secret: str, headers: dict[str, str], body: bytes, now: datetime
) -> dict[str, Any]:
    if len(body) > MAX_BODY_BYTES:
        raise WebhookRejected("body too large")
    header = {k.lower(): v for k, v in headers.items()}.get(source.signature_header.lower())
    if not header:
        raise WebhookRejected("missing signature")
    if source.scheme == "raw":
        expected = sign(secret, body)
        if not hmac.compare_digest(header.strip(), expected):
            raise WebhookRejected("invalid signature")
    else:
        parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
        try:
            ts = int(parts.get("t", ""))
        except ValueError as exc:
            raise WebhookRejected("invalid signature timestamp") from exc
        if abs(now.timestamp() - ts) > source.tolerance_seconds:
            raise WebhookRejected("signature timestamp outside tolerance (possible replay)")
        expected = sign(secret, body, timestamp=ts).split("v1=", 1)[1]
        if not hmac.compare_digest(parts.get("v1", ""), expected):
            raise WebhookRejected("invalid signature")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise WebhookRejected("body is not JSON") from exc
    if not isinstance(payload, dict):
        raise WebhookRejected("body must be a JSON object")
    event_id = dig(payload, source.event_id_path)
    event_type = dig(payload, source.event_type_path)
    if not isinstance(event_id, str | int) or not isinstance(event_type, str):
        raise WebhookRejected("event id/type missing")
    return payload


def event_row(
    source: WebhookSource, payload: dict[str, Any], body: bytes, now: datetime
) -> dict[str, Any]:
    from basecognition.canonical import format_timestamp
    from basecognition.providers.integrations.postgres import normalize_value

    raw_time = dig(payload, source.event_time_path) if source.event_time_path else None
    event_time: str | None = None
    if isinstance(raw_time, int) and not isinstance(raw_time, bool):
        event_time = format_timestamp(datetime.fromtimestamp(raw_time, tz=UTC))
    elif isinstance(raw_time, str):
        try:
            event_time = format_timestamp(datetime.fromisoformat(raw_time.replace("Z", "+00:00")))
        except ValueError:
            event_time = None
    key = dig(payload, source.task_key_path) if source.task_key_path else None
    return {
        "source_id": source.source_id,
        "event_id": str(dig(payload, source.event_id_path)),
        "namespace": source.namespace,
        "event_type": str(dig(payload, source.event_type_path)),
        "event_time": event_time,
        "task_key": key if isinstance(key, str) else None,
        "received_at": format_timestamp(now),
        "authenticated": True,
        "fields": {n: normalize_value(dig(payload, p)) for n, p in source.fields.items()},
        "body_digest": "sha256:" + hashlib.sha256(body).hexdigest(),
    }
