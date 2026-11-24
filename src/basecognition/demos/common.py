"""Shared demo plumbing: fixed clock, deterministic ids, scenario loading."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from basecognition.contracts.loader import parse_document

DATA_DIR = Path(__file__).parent / "data"


class FixedClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now = self.now + delta


def deterministic_ids(seed: str) -> Any:
    counter = itertools.count(1)

    def factory(prefix: str) -> str:
        return f"{prefix}_{seed}_{next(counter):03d}"

    return factory


@dataclass
class DemoResult:
    scenario: str
    expected: str
    actual: str
    receipt_text: str
    receipt_json: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


def load_scenarios(name: str) -> dict[str, Any]:
    return parse_document((DATA_DIR / f"{name}.yaml").read_text(encoding="utf-8"))
