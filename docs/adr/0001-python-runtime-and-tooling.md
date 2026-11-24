# ADR 0001: Python runtime, packaging and tooling

* Status: Accepted (2026-11-24)

## Context
The brief proposes Python for v1 (typed APIs, LLM experimentation, connectors, demos) while keeping
interfaces portable to a possible future Go runtime.

## Decision
* Python **>= 3.12** (developed and CI-tested on 3.12 and 3.13).
* `uv` for environments and the committed `uv.lock`; `hatchling` build backend; `src/` layout.
* Pydantic v2 strict models for every serialized type; JSON Schema exported from models.
* FastAPI + uvicorn (REST), Typer (CLI), official `mcp` Python SDK (MCP server/client),
  `httpx` (HTTP), `psycopg` 3 (PostgreSQL), Playwright (browser), `openai` (opt-in LLM adapter).
* Heavy or optional integrations live in optional dependency groups (`api`, `postgres`, `browser`,
  `mcp`, `llm`). Core domain modules never import transport or SaaS SDKs.
* Ruff (lint+format), mypy `--strict`, pytest (+pytest-asyncio, hypothesis).
* Single process, no Kubernetes/Kafka/Temporal/microservices for v1.

## Consequences
Fast iteration and a large ecosystem; lower raw throughput than Go. Domain logic depends only on
protocols (clock, storage, registry, providers, model) injected at composition time, so a port or
alternative transport does not require rewriting the engine.
