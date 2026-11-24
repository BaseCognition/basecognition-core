"""Secret handles. Contracts and stored config reference secrets; they never contain them."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

_HANDLE_RE = re.compile(r"^(env):([A-Z][A-Z0-9_]{0,127})$")


class SecretError(RuntimeError):
    pass


class SecretResolver:
    """Resolves ``env:NAME`` handles. Values are never logged or persisted."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ if environ is not None else os.environ

    def resolve(self, handle: str | None) -> str | None:
        if handle is None:
            return None
        match = _HANDLE_RE.match(handle)
        if not match:
            raise SecretError("secret handles must look like env:NAME")
        value = self._environ.get(match.group(2))
        if not value:
            raise SecretError(f"secret {handle} is not set")
        return value


_REDACT_PATTERNS = [
    re.compile(
        r"(?i)(authorization|api[_-]?key|token|secret|password)(\"?\s*[:=]\s*\"?)[^\s\",}]+"
    ),
    re.compile(r"\b(sk|rk|pk)_(live|test)_[A-Za-z0-9]{6,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"\b(postgres(?:ql)?://[^:\s]+:)[^@\s]+@"),
]


def redact(text: str) -> str:
    """Best-effort redaction for error messages and logs."""
    out = text
    for pattern in _REDACT_PATTERNS:
        if pattern.groups >= 2 and pattern.pattern.startswith("(?i)(authorization"):
            out = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
        elif pattern.pattern.startswith(r"\b(postgres"):
            out = pattern.sub(lambda m: f"{m.group(1)}[REDACTED]@", out)
        else:
            out = pattern.sub("[REDACTED]", out)
    return out
