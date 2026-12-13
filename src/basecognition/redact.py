"""Remove card numbers, emails and phone numbers before anything leaves the customer's process."""

import re
from typing import Any

MASK = "[redacted]"
KEEP = {
    "action_id",
    "session_id",
    "tenant",
    "agent",
    "tool",
    "at",
    "read_at",
    "attempt",
    "final",
    "source",
    "property_id",
    "sdk_version",
    "verifiers",
    "searches",
}
"""Fields that identify things rather than carry content. They are never redacted."""

_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_PATTERNS = [
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    re.compile(r"(?<![\w+])\+\d{8,15}\b"),
    re.compile(r"(?<!\w)\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\w)"),
]


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return MASK if _luhn(digits) else match.group()


def redact(value: Any) -> Any:
    if isinstance(value, str):
        value = _CARD.sub(_mask_card, value)
        for pattern in _PATTERNS:
            value = pattern.sub(MASK, value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


def redact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact a payload's content, keeping its identifying fields as they are."""
    return {k: v if k in KEEP else redact(v) for k, v in payload.items()}
