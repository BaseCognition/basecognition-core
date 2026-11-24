"""Intent resolution.

Priority (§4.2): explicit authorized structured intent > trusted structured workflow > optional
AI extraction from the original natural-language request > observed tool call (action-only).
The structured paths are deterministic and live in registration/binding. This module adds the
optional, opt-in natural-language path, which never runs unless a model adapter is configured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from basecognition.runtime.service import VerificationService


@dataclass
class IntentResolution:
    resolved: bool
    contract: str | None = None
    intent: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    ambiguity: list[str] = field(default_factory=list)
    model_id: str | None = None
    prompt_version: str | None = None
    reason: str = ""


def resolve_natural_language(
    service: VerificationService, text: str, *, contract: str | None = None
) -> IntentResolution:
    adapter = getattr(service, "model_adapter", None)
    if adapter is None:
        return IntentResolution(
            resolved=False,
            reason="natural-language intent requires the optional model resolver "
            "(ai.enabled); no model was called",
        )
    from basecognition.intent.nl import extract_intent

    return extract_intent(service, adapter, text, contract=contract)
