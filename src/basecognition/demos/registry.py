"""Registry of runnable demos."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from basecognition.demos import migration, refund
from basecognition.demos.common import DemoResult


@dataclass(frozen=True)
class Demo:
    scenarios: Callable[[], list[str]]
    run: Callable[[str], DemoResult]


DEMOS: dict[str, Demo] = {
    "refund": Demo(scenarios=refund.scenario_names, run=refund.run_scenario),
    "migration": Demo(scenarios=migration.scenario_names, run=migration.run_scenario),
}
