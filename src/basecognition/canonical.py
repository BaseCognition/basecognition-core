"""Canonical JSON serialization and SHA-256 digests (docs/adr/0004).

Rules: UTF-8, object keys sorted, compact separators, NaN/Infinity rejected, floats only when
finite, ``Decimal`` serialized as a string, datetimes normalized to RFC 3339 UTC with ``Z``.
Digests are ``sha256:<hex>``. A digest identifies content for comparison against a trusted
reference; it is not proof that the content is true.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel


class CanonicalizationError(ValueError):
    pass


def format_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise CanonicalizationError("naive datetime cannot be canonicalized")
    value = value.astimezone(UTC)
    text = value.strftime("%Y-%m-%dT%H:%M:%S")
    if value.microsecond:
        text += f".{value.microsecond:06d}".rstrip("0")
    return text + "Z"


def to_canonical_obj(value: Any) -> Any:
    """Convert to a JSON-compatible structure following the canonical rules."""
    if isinstance(value, BaseModel):
        return to_canonical_obj(value.model_dump(mode="python"))
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, Enum):
        return to_canonical_obj(value.value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalizationError("NaN/Infinity are not allowed")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise CanonicalizationError("NaN/Infinity are not allowed")
        return str(value)
    if isinstance(value, datetime):
        return format_timestamp(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError(f"non-string key {key!r}")
            out[key] = to_canonical_obj(item)
        return out
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [to_canonical_obj(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(to_canonical_obj(v) for v in value)
    raise CanonicalizationError(f"unsupported type {type(value).__name__}")


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        to_canonical_obj(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_bytes(value)).hexdigest()
