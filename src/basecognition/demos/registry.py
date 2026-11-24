"""Registry of runnable demos."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from basecognition.demos import compiler, migration, offboarding, pr, refund, support
from basecognition.demos.common import DemoResult


@dataclass(frozen=True)
class Demo:
    scenarios: Callable[[], list[str]]
    run: Callable[[str], DemoResult]


DEMOS: dict[str, Demo] = {
    "support": Demo(scenarios=support.scenario_names, run=support.run_scenario),
    "offboarding": Demo(scenarios=offboarding.scenario_names, run=offboarding.run_scenario),
    "refund": Demo(scenarios=refund.scenario_names, run=refund.run_scenario),
    "pr": Demo(scenarios=pr.scenario_names, run=pr.run_scenario),
    "compiler": Demo(scenarios=compiler.scenario_names, run=compiler.run_scenario),
    "migration": Demo(scenarios=migration.scenario_names, run=migration.run_scenario),
}
