"""MCP server: verification tools for agents (stdio transport; logs go to stderr).

Exposed tools: register_task, ingest_event, verify_task, get_receipt, list_contracts,
get_contract. Contract approval, secrets, connections and commands are never exposed. The
session role is fixed by the operator at launch (default ``agent``: may register tasks
without intent, ingest untrusted events, verify and read receipts). An executing agent cannot
claim authoritative intent unless the operator launched the server as an intent authority.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from basecognition.runtime.service import ServiceError, VerificationService
from basecognition.security.roles import AuthorizationError, Principal, Role


def build_server(
    service: VerificationService, role: str = "agent", namespaces: tuple[str, ...] = ("default",)
) -> FastMCP:
    if role == "admin":
        raise ValueError("the MCP server never runs with the admin role")
    principal = Principal(name=f"mcp-{role}", role=Role(role), namespaces=frozenset(namespaces))
    server = FastMCP("basecognition")
    read_only = ToolAnnotations(readOnlyHint=True)

    def guard(fn: Any) -> Any:
        try:
            return fn()
        except (ServiceError, AuthorizationError) as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc

    @server.tool(
        description="Register a task pinned to a contract (id@version). Intent can "
        "only be supplied if this server runs as an intent authority."
    )
    async def register_task(
        task_id: str,
        contract: str,
        intent: dict[str, Any] | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        from basecognition.models.common import Scope

        try:
            task = await service.aregister_task(
                task_id=task_id,
                contract=contract,
                intent=intent,
                scopes=[Scope(s) for s in scopes] if scopes else None,
                principal=principal,
                supplied_by="mcp",
            )
        except (ServiceError, AuthorizationError) as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc
        return {
            "task_id": task.task_id,
            "contract": task.contract_ref,
            "intent_registered": task.intent is not None,
        }

    @server.tool(description="Record an observed (untrusted) tool call for a task.")
    def ingest_event(
        task_id: str,
        event_id: str,
        operation: str,
        arguments: dict[str, Any] | None = None,
        result_hint: dict[str, Any] | None = None,
        claimed_status: str | None = None,
    ) -> dict[str, Any]:
        ev, inserted = guard(
            lambda: service.ingest_event(
                task_id,
                {
                    "event_id": event_id,
                    "operation": operation,
                    "arguments": arguments or {},
                    "result_hint": result_hint,
                    "claimed_status": claimed_status,
                },
                principal,
            )
        )
        return {"event_id": ev.event_id, "inserted": inserted}

    @server.tool(
        description="Run one verification attempt; returns the receipt status, "
        "per-scope outcomes and failed or unresolved checks."
    )
    async def verify_task(task_id: str) -> dict[str, Any]:
        try:
            r = await service.averify(task_id, principal=principal)
        except (ServiceError, AuthorizationError) as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc
        return {
            "receipt_id": r.receipt_id,
            "status": r.status.value,
            "final": r.final,
            "outcomes": [
                {
                    "outcome_id": o.outcome_id,
                    "status": o.status.value,
                    "scopes": {s.scope.value: s.status.value for s in o.scopes},
                }
                for o in r.outcomes
            ],
            "unresolved_checks": [
                {"check": c.check_id, "verdict": c.verdict.value, "reason": c.reason_code}
                for c in r.checks
                if c.required and c.verdict.value != "PASS" and c.verdict.value != "NOT_ASSESSED"
            ],
            "limitations": r.limitations,
        }

    @server.tool(description="Fetch a stored receipt by id.", annotations=read_only)
    def get_receipt(receipt_id: str) -> dict[str, Any]:
        return dict(
            guard(lambda: service.get_receipt(receipt_id, principal)).model_dump(mode="json")
        )

    @server.tool(description="List registered contract versions.", annotations=read_only)
    def list_contracts() -> list[dict[str, Any]]:
        return [{"ref": e.ref, "status": e.status.value} for e in service.registry.entries()]

    @server.tool(
        description="Inspect a pinned contract version (id@version).", annotations=read_only
    )
    def get_contract(ref: str) -> dict[str, Any]:
        entry = guard(lambda: service.registry.get_ref(ref))
        return {
            "ref": entry.ref,
            "status": entry.status.value,
            "digest": entry.digest,
            "limitations": entry.contract.limitations,
            "contract": entry.contract.model_dump(mode="json"),
        }

    return server


def run_stdio(service: VerificationService, role: str = "agent") -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    build_server(service, role).run("stdio")
