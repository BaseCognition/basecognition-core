"""Security regression tests (§16). Not a claim of an independent security audit."""

import ast
from pathlib import Path

import pytest

from basecognition.evidence.provider import ProviderError
from basecognition.providers.generic.http import check_destination
from basecognition.security.secrets import SecretError, SecretResolver, redact

SRC = Path(__file__).resolve().parents[2] / "src" / "basecognition"


def test_no_eval_exec_or_shell_in_source() -> None:
    offenders = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name in {"eval", "exec", "compile"} and isinstance(fn, ast.Name):
                    offenders.append(f"{path}:{node.lineno}:{name}")
                if name in {"system", "popen"}:
                    offenders.append(f"{path}:{node.lineno}:{name}")
                for kw in node.keywords:
                    if kw.arg == "shell" and getattr(kw.value, "value", False) is True:
                        offenders.append(f"{path}:{node.lineno}:shell=True")
    assert offenders == []


@pytest.mark.parametrize(
    ("url", "allowed", "private"),
    [
        ("https://evil.example.com/x", ["api.stripe.com"], False),
        ("http://api.stripe.com/x", ["api.stripe.com"], False),
        ("https://169.254.169.254/latest/meta-data", ["169.254.169.254"], True),
        ("https://metadata.google.internal/x", ["metadata.google.internal"], True),
        ("https://127.0.0.1/x", ["127.0.0.1"], False),
        ("https://10.0.0.5/x", ["10.0.0.5"], False),
        ("https://user:pass@api.stripe.com/x", ["api.stripe.com"], False),
        ("https://[::1]/x", ["::1"], False),
        ("https://0.0.0.0/x", ["0.0.0.0"], True),
    ],
)
def test_ssrf_destinations_blocked(url: str, allowed: list[str], private: bool) -> None:
    with pytest.raises(ProviderError):
        check_destination(url, allowed, allow_private=private, resolve=False)


def test_private_destination_allowed_only_with_explicit_config() -> None:
    check_destination("http://127.0.0.1:8080/x", ["127.0.0.1"], allow_private=True, resolve=False)


def test_dns_rebinding_to_loopback_blocked() -> None:
    with pytest.raises(ProviderError):
        check_destination("https://localhost/x", ["localhost"], allow_private=False, resolve=True)


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer sk_test_abcdefghijklmnop",
        'api_key="sk_live_abcdefghijklmnop"',
        "postgres://user:hunter2@db/x",
        "token=ghp_abcdefghijklmnopqrstuvwxyz0123",
    ],
)
def test_redaction(text: str) -> None:
    out = redact(text)
    for secret in ("abcdefghijklmnop", "hunter2", "ghp_abcdefghijklmnopqrstuvwxyz0123"):
        assert secret not in out


def test_secret_handles_only_env() -> None:
    r = SecretResolver({"X": "v"})
    assert r.resolve("env:X") == "v"
    for bad in ["X", "file:/etc/passwd", "env:x", "env:"]:
        with pytest.raises(SecretError):
            r.resolve(bad)


def test_no_model_or_network_imports_in_deterministic_core() -> None:
    core = ["engine", "contracts", "receipts", "models", "storage"]
    for pkg in core:
        for path in (SRC / pkg).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for forbidden in ("import openai", "import httpx", "import requests", "socket"):
                assert forbidden not in text, f"{path} imports {forbidden}"


def test_secret_values_never_stored(harness) -> None:
    import os

    from tests.conftest import refund
    from tests.unit.runtime.test_service import event, register

    os.environ["BC_TEST_STRIPE_KEY"] = "sk_test_supersecretvalue123"
    try:
        h = harness([refund("re_1")], api_key="sk_test_supersecretvalue123")
        h.service = h.make_service(secret="env:BC_TEST_STRIPE_KEY")
        register(h.service)
        event(h.service)
        h.service.verify("t1")
        dump = "\n".join(h.service.store._conn.iterdump())
        assert "supersecretvalue" not in dump
    finally:
        del os.environ["BC_TEST_STRIPE_KEY"]
