"""Remove card numbers, emails and phone numbers before anything leaves the customer's process."""

import re
from typing import Any

MASK = "[redacted]"
_PATTERNS = [
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    re.compile(r"(?<![\w+])\+\d{8,15}\b"),
    re.compile(r"(?<!\w)\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\w)"),
]


def redact(value: Any) -> Any:
    if isinstance(value, str):
        for pattern in _PATTERNS:
            value = pattern.sub(MASK, value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value
