"""Local, deterministic fixture sources for offline demos and tests. Never live systems."""

from __future__ import annotations

from collections.abc import Callable

import httpx

TransportFactory = Callable[[], httpx.AsyncBaseTransport]


class FixtureTransports:
    """Named in-process fixture transports (``fixture:<name>`` in a connection config)."""

    def __init__(self) -> None:
        self._factories: dict[str, TransportFactory] = {}

    def register(self, name: str, factory: TransportFactory) -> None:
        self._factories[name] = factory

    def __call__(self, ref: str) -> httpx.AsyncBaseTransport | None:
        name = ref.removeprefix("fixture:")
        factory = self._factories.get(name)
        return factory() if factory else None
