"""MCP client provider against a real stdio fixture MCP server subprocess."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from basecognition.evidence.provider import CollectionContext, ConnectionConfig
from basecognition.models.common import CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import EvidenceRequest
from basecognition.providers.generic.mcp_client import MCPClientProvider
from basecognition.security.secrets import SecretResolver

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


@pytest.fixture
def data_file(tmp_path: Path) -> Path:
    p = tmp_path / "tickets.json"
    p.write_text(
        json.dumps({"tickets": {"T-1": {"id": "T-1", "status": "solved", "external_id": "task-9"}}})
    )
    return p


def run(data_file: Path, tool="get_ticket", params=None, task_key="task-9", **over):
    server = {
        "command": sys.executable,
        "args": ["-m", "basecognition.fixtures.mcp_ticket_server", str(data_file)],
        "expected_name": "fixture-tickets",
        "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
    }
    server.update(over.pop("server", {}))
    options = {
        "server": server,
        "fixture": True,
        "tools": {
            "get_ticket": {
                "params": {"ticket_id": "string"},
                "id_field": "id",
                "task_key_field": "external_id",
                **over,
            }
        },
    }
    conn = ConnectionConfig(
        connection_id="mcp_tickets", provider_id="mcp", allowed_operations=[tool], options=options
    )
    ctx = CollectionContext(
        task_id="t",
        namespace="default",
        run_id="r",
        attempt=1,
        spec_id="s",
        evidence_id="ev",
        now=NOW,
        deadline=NOW,
        connection=conn,
        secrets=SecretResolver({}),
    )
    req = EvidenceRequest(
        provider_id="mcp",
        connection_id="mcp_tickets",
        operation_id=tool,
        typed_parameters=params or {"ticket_id": "T-1"},
        task_key=task_key,
    )
    return asyncio.run(MCPClientProvider().collect(req, ctx))


def test_mcp_tool_evidence_and_correlation(data_file: Path) -> None:
    env = run(data_file)
    assert env.error is None, env.error
    assert env.data["status"] == "solved"
    assert env.source_identity == "fixture-tickets"
    assert env.correlation.status is CorrelationStatus.TASK_BOUND


def test_pinned_identity_mismatch_rejected(data_file: Path) -> None:
    env = run(data_file, server={"expected_name": "someone-else"})
    assert env.error.code is EvidenceErrorCode.FORBIDDEN


def test_schema_drift_detected(data_file: Path) -> None:
    env = run(data_file, schema_digest="sha256:" + "0" * 64)
    assert env.error.code is EvidenceErrorCode.SCHEMA_MISMATCH


def test_non_allowlisted_tool_denied(data_file: Path) -> None:
    env = run(data_file, tool="delete_ticket")
    assert env.error.code is EvidenceErrorCode.POLICY_DENIED


def test_missing_ticket_not_authoritative(data_file: Path) -> None:
    env = run(data_file, params={"ticket_id": "T-404"})
    assert env.error.code is EvidenceErrorCode.NOT_FOUND and env.error.retriable
