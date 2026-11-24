"""Model adapters returning *validated structured output* only.

Adapters have no tools, no network access beyond their own API, and no credentials other than
their API key. Their output is untrusted until validated against a Pydantic schema and then
against BaseCognition's own rules (allowed contracts, typed inputs, static contract validation).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from basecognition.security.secrets import SecretResolver, redact

T = TypeVar("T", bound=BaseModel)


class ModelError(RuntimeError):
    """The model call failed or returned output that does not validate."""


@dataclass(frozen=True)
class ModelCall:
    purpose: str
    prompt_version: str
    system: str
    user: str


class ModelAdapter(Protocol):
    model_id: str

    def complete_structured(self, call: ModelCall, schema: type[T]) -> T: ...


def _validate[M: BaseModel](raw: str, schema: type[M]) -> M:
    try:
        return schema.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as exc:
        raise ModelError(f"model output did not validate: {str(exc)[:300]}") from exc


@dataclass
class FakeModelAdapter:
    """Deterministic adapter for tests and offline demos.

    ``responses`` maps a purpose to a JSON-able payload or to a function of the call. Every call
    is recorded so tests can assert exactly what (minimized) data would have been sent.
    """

    responses: dict[str, Any] = field(default_factory=dict)
    model_id: str = "fake-model/1"
    calls: list[ModelCall] = field(default_factory=list)

    def complete_structured(self, call: ModelCall, schema: type[T]) -> T:
        self.calls.append(call)
        if call.purpose not in self.responses:
            raise ModelError(f"fake model has no response for {call.purpose!r}")
        response = self.responses[call.purpose]
        payload = response(call) if callable(response) else response
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return _validate(raw, schema)


class OpenAIModelAdapter:
    """OpenAI chat-completions adapter (JSON mode + local schema validation). Opt-in only."""

    def __init__(
        self,
        model: str,
        api_key_handle: str = "env:OPENAI_API_KEY",
        *,
        secrets: SecretResolver | None = None,
        base_url: str | None = None,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.model_id = f"openai/{model}"
        self._model = model
        key = (secrets or SecretResolver()).resolve(api_key_handle)
        if client_factory is None:
            from openai import OpenAI

            client_factory = OpenAI
        kwargs: dict[str, Any] = {"api_key": key, "max_retries": 1, "timeout": 60}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = client_factory(**kwargs)

    def complete_structured(self, call: ModelCall, schema: type[T]) -> T:
        system = (
            call.system + "\n\nRespond with a single JSON object that validates against "
            "this JSON Schema. Do not include commentary.\n"
            + json.dumps(schema.model_json_schema(), sort_keys=True)
        )
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": call.user},
                ],
            )
        except Exception as exc:
            raise ModelError(redact(f"model call failed: {type(exc).__name__}")) from exc
        content = response.choices[0].message.content if response.choices else None
        if not content:
            raise ModelError("model returned no content")
        return _validate(content, schema)
