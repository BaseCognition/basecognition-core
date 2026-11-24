"""Provider-agnostic, opt-in model adapters (ADR 0007). Never used unless configured."""

from basecognition.llm.adapter import (
    FakeModelAdapter,
    ModelAdapter,
    ModelCall,
    ModelError,
    OpenAIModelAdapter,
)

__all__ = ["FakeModelAdapter", "ModelAdapter", "ModelCall", "ModelError", "OpenAIModelAdapter"]
