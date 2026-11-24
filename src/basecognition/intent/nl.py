"""Model-assisted intent extraction (implemented in M5)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from basecognition.runtime.service import VerificationService

if TYPE_CHECKING:
    from basecognition.intent.resolver import IntentResolution


def extract_intent(
    service: VerificationService, adapter: Any, text: str, *, contract: str | None = None
) -> IntentResolution:
    from basecognition.intent.resolver import IntentResolution

    return IntentResolution(resolved=False, reason="model-assisted extraction not yet available")
