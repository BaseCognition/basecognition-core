"""TypeScript client against the live Python runtime + schema consistency with Pydantic."""

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from basecognition.api.app import create_app
from basecognition.config import ApiConfig, ApiToken
from basecognition.models.receipt import (
    AssertionResult,
    Coverage,
    EvidenceSummary,
    OutcomeResult,
    ScopeResult,
    VerificationReceipt,
)
from basecognition.security.secrets import SecretResolver
from tests.conftest import refund

TS = Path(__file__).resolve().parents[2] / "sdks" / "typescript"
TYPES = (TS / "src" / "types.ts").read_text()


def _interface_fields(name: str) -> set[str]:
    m = re.search(rf"export interface {name} \{{(.*?)\n\}}", TYPES, re.S)
    assert m, name
    return set(re.findall(r"^\s+([a-z_]+)\??:", m.group(1), re.M))


@pytest.mark.parametrize(
    "model",
    [VerificationReceipt, OutcomeResult, AssertionResult, EvidenceSummary, ScopeResult, Coverage],
)
def test_ts_types_match_pydantic_models(model) -> None:
    assert _interface_fields(model.__name__) == set(model.model_fields)


@pytest.mark.skipif(
    shutil.which("node") is None or not (TS / "node_modules").exists(),
    reason="node or sdks/typescript/node_modules not available",
)
def test_typescript_client_live(harness) -> None:
    import uvicorn

    h = harness([refund("re_1", 5000)])
    cfg = ApiConfig(tokens=[ApiToken(name="portal", role="intent_authority", token="env:T")])
    app = create_app(h.service, cfg, SecretResolver({"T": "ts-portal-token-123456"}))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        env = {
            **os.environ,
            "BASECOGNITION_URL": f"http://127.0.0.1:{port}",
            "BASECOGNITION_TOKEN": "ts-portal-token-123456",
            "NO_PROXY": "127.0.0.1",
        }
        out = subprocess.run(
            ["npm", "test"],
            cwd=TS,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-2000:]
        assert "# fail 0" in out.stdout and "# skipped 0" in out.stdout
    finally:
        server.should_exit = True
        thread.join(timeout=10)
