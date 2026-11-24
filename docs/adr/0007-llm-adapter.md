# ADR 0007: Optional model adapter

* Status: Accepted (2026-11-24)

## Decision
A provider-agnostic `ModelAdapter` protocol returns validated structured output (Pydantic) for
two uses only: natural-language intent extraction and draft contract compilation. Implementations:
`FakeModelAdapter` (deterministic, used in all tests) and `OpenAIModelAdapter` (optional `llm`
extra, structured outputs, API key from `env:OPENAI_API_KEY`). Disabled unless configured.
Model ID, prompt template version and input-origin references are recorded. The adapter has no
tools, no credentials beyond its own API key, and its output can never approve a contract, widen a
connector allowlist or bypass validation. Data sent is minimized and disclosed in `docs/compiler.md`.
