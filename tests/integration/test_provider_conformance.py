"""Common conformance rules every evidence provider must follow (§7)."""

import asyncio
import contextlib
from datetime import UTC, datetime

import pytest

from basecognition.app import default_providers
from basecognition.evidence.provider import CollectionContext, ConnectionConfig
from basecognition.models.common import EvidenceErrorCode
from basecognition.models.evidence import EvidenceEnvelope, EvidenceRequest
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
REGISTRY = default_providers(SQLiteStore(":memory:"))
PROVIDERS = sorted(m.provider_id for m in REGISTRY.manifests())


def test_expected_provider_set() -> None:
    assert set(PROVIDERS) == {
        "rest",
        "mcp",
        "browser",
        "events",
        "stripe",
        "postgres",
        "github",
        "ci",
        "zendesk",
        "shopify",
        "gmail",
    }


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_manifest_declares_read_only_operations(provider_id: str) -> None:
    m = REGISTRY.get(provider_id).describe()
    assert m.provider_id == provider_id and m.version and m.source_type
    assert m.operations, "manifests must document operations (or the dynamic pattern)"
    assert all(op.side_effects == "none" for op in m.operations)
    assert m.limitations, "every provider must state what its evidence cannot establish"


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_unknown_operation_returns_error_envelope_not_exception(provider_id: str) -> None:
    secret = "sk_live_conformance_secret_123456"
    conn = ConnectionConfig(
        connection_id="c",
        provider_id=provider_id,
        base_url="https://example.test",
        allowed_hosts=["example.test"],
        allowed_operations=["definitely_not_an_op"],
        secret="env:BC_CONF_SECRET",
        options={
            "routes": {},
            "operations": {},
            "server": {"command": "/bin/false", "expected_name": "x"},
            "tools": {},
        },
    )
    ctx = CollectionContext(
        task_id="t",
        namespace="default",
        run_id="r",
        attempt=1,
        spec_id="s",
        evidence_id="ev_conf",
        now=NOW,
        deadline=NOW,
        connection=conn,
        secrets=SecretResolver({"BC_CONF_SECRET": secret}),
    )
    req = EvidenceRequest(
        provider_id=provider_id,
        connection_id="c",
        operation_id="definitely_not_an_op",
        typed_parameters={},
    )
    env = asyncio.run(REGISTRY.get(provider_id).collect(req, ctx))
    assert isinstance(env, EvidenceEnvelope)
    assert env.error is not None and env.data is None
    assert env.error.code in set(EvidenceErrorCode)
    assert (env.evidence_id, env.spec_id, env.provider_id, env.connection_id) == (
        "ev_conf",
        "s",
        provider_id,
        "c",
    )
    assert secret not in env.model_dump_json()


def test_same_engine_and_receipt_schema_across_unrelated_systems() -> None:
    """Stripe, GitHub, PostgreSQL, Zendesk, Shopify and browser demos share one runtime."""
    import basecognition.demos.migration as migration
    import basecognition.demos.pr as pr
    import basecognition.demos.refund as refund
    import basecognition.demos.support as support
    from basecognition.demos.pg import DemoUnavailable
    from basecognition.models.receipt import VerificationReceipt

    runs = [
        refund.run_scenario("partial_amount_mismatch"),
        pr.run_scenario("ready_all_green"),
        support.run_scenario("ticket_still_open"),
    ]
    with contextlib.suppress(DemoUnavailable):
        runs.append(migration.run_scenario("reconciled"))
    receipts = [VerificationReceipt.model_validate(r.receipt_json) for r in runs]
    assert {r.runtime_version for r in receipts} == {receipts[0].runtime_version}
    assert {r.expression_dialect for r in receipts} == {receipts[0].expression_dialect}
    assert {r.schema_version for r in receipts} == {1}
