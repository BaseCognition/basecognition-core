"""Rules: what the record must show after an action.

A rule belongs to one tool. Each check is a CEL expression over four names:
`asked` (what the customer asked for), `action` (tool name, args and result),
`record` (what the source system shows) and `tenant`.
"""

from typing import Any

from pydantic import BaseModel, Field


class PolicyCheck(BaseModel):
    id: str
    check: str
    message: str


class Rule(BaseModel):
    id: str
    tool: str
    version: int = 1
    execution: str | None = None
    """Intent vs execution: did the agent attempt what was asked?"""
    outcome: str | None = None
    """Intent vs outcome: does the record show what was asked?"""
    applied: str
    """Execution vs outcome: does the record show what the agent did?"""
    policy: list[PolicyCheck] = Field(default_factory=list)
    rechecks: list[int] = Field(default_factory=lambda: [60, 300, 600])
    """Seconds after the action at which to read again while the record is missing or behind."""


def load_rules(items: list[dict[str, Any]]) -> dict[str, Rule]:
    """Parse rules and index them by tool. The newest version of a tool's rule wins."""
    rules: dict[str, Rule] = {}
    for item in items:
        rule = Rule.model_validate(item)
        current = rules.get(rule.tool)
        if current is None or rule.version > current.version:
            rules[rule.tool] = rule
    return rules
