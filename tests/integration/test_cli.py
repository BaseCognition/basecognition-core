"""CLI end to end through a real config file and on-disk store."""

import json
from pathlib import Path

from typer.testing import CliRunner

from basecognition.cli.main import app

RUNNER = CliRunner()


def _config(tmp_path: Path, extra: str = "") -> Path:
    cfg = tmp_path / "basecognition.yaml"
    cfg.write_text(f"store: {tmp_path / 'bc.db'}\nconnections:\n" + (extra or "  []\n"))
    return cfg


def test_init_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "basecognition.yaml"
    assert RUNNER.invoke(app, ["init", str(target)]).exit_code == 0
    assert RUNNER.invoke(app, ["init", str(target)]).exit_code == 2


def test_contracts_list_show_json(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    out = RUNNER.invoke(app, ["contracts", "list", "-c", str(cfg), "--json"])
    rows = json.loads(out.output)
    assert sum(1 for r in rows if r["status"] == "approved") >= 25
    show = RUNNER.invoke(
        app, ["contracts", "show", "stripe.refund_completed@1.0.0", "-c", str(cfg)]
    )
    assert "limitations:" in show.output


def test_register_ingest_verify_replay_export(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    intent = json.dumps(
        {
            "payment_id": "pi_1",
            "request_id": "r1",
            "requested_amount_minor": 100,
            "currency": "usd",
            "requested_at": "2026-11-24T12:00:00Z",
        }
    )
    r = RUNNER.invoke(
        app,
        [
            "tasks",
            "register",
            "t1",
            "--contract",
            "stripe.refund_completed@1.0.0",
            "--intent",
            intent,
            "-c",
            str(cfg),
        ],
    )
    assert r.exit_code == 0, r.output
    ev = json.dumps(
        {
            "event_id": "e1",
            "operation": "stripe.refund",
            "arguments": {"payment_id": "pi_1", "amount_minor": 100},
        }
    )
    assert (
        RUNNER.invoke(app, ["events", "ingest", "t1", "--event", ev, "-c", str(cfg)]).exit_code == 0
    )
    # No connection configured: evidence cannot be collected -> inconclusive (exit 4) when final.
    v = RUNNER.invoke(app, ["verify", "t1", "--final", "--json", "-c", str(cfg)])
    assert v.exit_code == 4, v.output
    receipt = json.loads(v.output)
    assert receipt["status"] == "INCONCLUSIVE"
    rp = RUNNER.invoke(app, ["receipts", "replay", receipt["receipt_id"], "-c", str(cfg)])
    assert rp.exit_code == 0 and "MATCHES" in rp.output
    out = tmp_path / "receipts.json"
    assert RUNNER.invoke(app, ["receipts", "export", "t1", str(out), "-c", str(cfg)]).exit_code == 0
    assert json.loads(out.read_text())[0]["receipt_id"] == receipt["receipt_id"]


def test_connections_check(tmp_path: Path) -> None:
    bad = _config(
        tmp_path,
        (
            "  - {connection_id: payments_read, provider_id: stripe, "
            "base_url: 'https://api.stripe.com', secret: 'env:BC_NOT_SET_ANYWHERE', "
            "allowed_operations: [refunds_create]}\n"
        ),
    )
    r = RUNNER.invoke(app, ["connections", "check", "-c", str(bad)])
    assert r.exit_code == 2
    assert "not a read operation" in r.output and "allowed_hosts is empty" in r.output


def test_providers_list_and_doctor(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    out = RUNNER.invoke(app, ["providers", "list", "-c", str(cfg)]).output
    for p in (
        "stripe",
        "github",
        "postgres",
        "zendesk",
        "shopify",
        "gmail",
        "rest",
        "mcp",
        "browser",
        "ci",
        "events",
    ):
        assert p in out
    assert "approved" in RUNNER.invoke(app, ["doctor", "-c", str(cfg)]).output


def test_serve_refuses_public_bind_without_tokens(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    r = RUNNER.invoke(app, ["serve", "-c", str(cfg), "--host", "0.0.0.0"])
    assert r.exit_code == 2 and "refusing" in r.output
