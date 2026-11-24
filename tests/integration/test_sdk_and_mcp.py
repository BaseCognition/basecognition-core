"""Python SDK and MCP server over the same runtime as REST/CLI."""

import asyncio
import json
import sys
import textwrap
from pathlib import Path

import pytest

from basecognition import BaseCognition
from basecognition.runtime.service import ServiceError
from basecognition.security.roles import AuthorizationError
from tests.conftest import CONTRACT, INTENT, refund


def test_sdk_readme_flow(harness) -> None:
    h = harness([refund("re_1", 5000)])
    bc = BaseCognition(service=h.service)
    task = bc.register_task(
        "task_456", intent={"operation": "stripe.refund", **INTENT}, contract=CONTRACT
    )
    bc.ingest_event(
        task.id,
        {
            "event_id": "event_demo",
            "operation": "stripe.refund",
            "arguments": {"payment_id": "pi_t", "amount_minor": 5000},
            "claimed_status": "success",
        },
    )
    receipt = bc.verify(task.id)
    assert receipt.status.value == "FAILED"
    assert bc.replay(receipt.receipt_id).matches
    assert any(c["ref"] == CONTRACT for c in bc.list_contracts())


def test_sdk_one_shot(harness) -> None:
    h = harness([refund("re_1")])
    bc = BaseCognition(service=h.service)
    r = bc.verify(
        contract=CONTRACT,
        inputs=INTENT,
        context={
            "events": [
                {
                    "operation": "stripe.refund",
                    "arguments": {"payment_id": "pi_t", "amount_minor": 10000},
                }
            ]
        },
    )
    assert r.status.value == "VERIFIED"
    with pytest.raises(ServiceError):
        bc.verify()


def test_sdk_agent_role_cannot_assert_intent(harness) -> None:
    bc = BaseCognition(service=harness().service, role="agent")
    with pytest.raises(AuthorizationError):
        bc.register_task("t1", intent=INTENT, contract=CONTRACT)


def test_sdk_natural_language_unresolved_without_model(harness) -> None:
    bc = BaseCognition(service=harness().service)
    with pytest.raises(ServiceError, match="no model was called"):
        bc.register_task("t1", intent="Refund $100 for order 123", contract=CONTRACT)


SERVER = textwrap.dedent("""
    import sys
    from tests.conftest import Harness, refund
    from pathlib import Path
    from basecognition.mcp_server.server import run_stdio
    h = Harness(Path(sys.argv[1]), [refund("re_1", 5000)])
    run_stdio(h.service, sys.argv[2])
""")


def _call(tmp_path: Path, role: str, calls: list[tuple[str, dict]]) -> list:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    script = tmp_path / "srv.py"
    script.write_text(SERVER)
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(script), str(tmp_path), role],
        env={"PYTHONPATH": f"{root}:{root / 'src'}", "PATH": "/usr/bin:/bin"},
        cwd=str(root),
    )

    async def go() -> list:
        out = []
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            out.append(tools)
            for name, args in calls:
                res = await s.call_tool(name, args)
                text = res.content[0].text if res.content else ""
                out.append((res.isError, json.loads(text) if not res.isError else text))
        return out

    return asyncio.run(go())


def test_mcp_server_tools_and_flow(tmp_path: Path) -> None:
    out = _call(
        tmp_path,
        "intent_authority",
        [
            ("register_task", {"task_id": "t1", "contract": CONTRACT, "intent": INTENT}),
            (
                "ingest_event",
                {
                    "task_id": "t1",
                    "event_id": "e1",
                    "operation": "stripe.refund",
                    "arguments": {"payment_id": "pi_t", "amount_minor": 5000},
                },
            ),
            ("verify_task", {"task_id": "t1"}),
        ],
    )
    assert out[0] == {
        "register_task",
        "ingest_event",
        "verify_task",
        "get_receipt",
        "list_contracts",
        "get_contract",
    }
    verdict = out[3][1]
    assert verdict["status"] == "FAILED"
    assert verdict["outcomes"][0]["scopes"] == {
        "action": "VERIFIED",
        "intent": "FAILED",
        "policy": "NOT_ASSESSED",
    }


def test_mcp_agent_role_cannot_register_intent(tmp_path: Path) -> None:
    out = _call(
        tmp_path,
        "agent",
        [("register_task", {"task_id": "t1", "contract": CONTRACT, "intent": INTENT})],
    )
    is_error, text = out[1]
    assert is_error and "AuthorizationError" in text


def test_mcp_never_admin() -> None:
    from basecognition.mcp_server.server import build_server

    with pytest.raises(ValueError):
        build_server(None, "admin")  # type: ignore[arg-type]
