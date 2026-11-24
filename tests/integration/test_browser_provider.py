"""Browser provider against the local mock portal (real headless Chromium)."""

import asyncio
from datetime import UTC, datetime

import pytest

from basecognition.evidence.provider import CollectionContext, ConnectionConfig
from basecognition.fixtures.portal import MockPortal
from basecognition.models.common import EvidenceErrorCode
from basecognition.models.evidence import EvidenceRequest
from basecognition.providers.generic.browser import BrowserProvider, chromium_available
from basecognition.security.secrets import SecretResolver

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not chromium_available(), reason="no Chromium available"),
]
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
DATA = {
    "employees": {
        "E-1": {
            "id": "E-1",
            "name": "Ada",
            "status": "disabled",
            "apps": {"crm": "revoked", "git": "active"},
        }
    }
}
ROUTES = {
    "employee_access": {
        "path": "/employees/{employee_id}",
        "params": {"employee_id": "string"},
        "wait_for": "#employee",
        "fields": {
            "employee_id": {"selector": "#employee", "attr": "data-employee-id"},
            "account_status": {"selector": "#account-status"},
        },
        "lists": {
            "apps": {
                "selector": "tr.app",
                "fields": {"app": {"attr": "data-app"}, "access": {"selector": "td.access"}},
            }
        },
    }
}


def collect(portal: MockPortal, params: dict, **over):
    host = portal.base_url.split("//")[1].split(":")[0]
    conn = ConnectionConfig(
        connection_id="portal",
        provider_id="browser",
        base_url=over.pop("base_url", portal.base_url),
        allowed_hosts=over.pop("allowed_hosts", [host]),
        allow_private_network=True,
        allowed_operations=["employee_access"],
        options={"routes": ROUTES, "fixture": True},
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
        provider_id="browser",
        connection_id="portal",
        operation_id=over.pop("op", "employee_access"),
        typed_parameters=params,
    )
    return asyncio.run(BrowserProvider().collect(req, ctx))


def test_extracts_fields_and_lists_and_blocks_third_party() -> None:
    with MockPortal(DATA) as portal:
        env = collect(portal, {"employee_id": "E-1"})
    assert env.error is None, env.error
    assert env.data["account_status"] == "disabled"
    assert env.data["apps"] == [
        {"app": "crm", "access": "revoked"},
        {"app": "git", "access": "active"},
    ]
    assert env.data["_blocked_requests"] >= 1  # the third-party tracking pixel was aborted


def test_selector_drift_is_schema_mismatch() -> None:
    with MockPortal({**DATA, "drift": True}) as portal:
        env = collect(portal, {"employee_id": "E-1"})
    assert env.error.code is EvidenceErrorCode.SCHEMA_MISMATCH


def test_unknown_employee_not_authoritative() -> None:
    with MockPortal(DATA) as portal:
        env = collect(portal, {"employee_id": "E-404"})
    assert env.error.code is EvidenceErrorCode.NOT_FOUND and env.error.retriable


def test_portal_down_retriable() -> None:
    with MockPortal({**DATA, "down": True}) as portal:
        env = collect(portal, {"employee_id": "E-1"})
    assert env.error.code is EvidenceErrorCode.UNAVAILABLE


def test_non_allowlisted_host_and_route_denied() -> None:
    with MockPortal(DATA) as portal:
        assert collect(
            portal, {"employee_id": "E-1"}, allowed_hosts=["portal.example.test"]
        ).error.code is (EvidenceErrorCode.POLICY_DENIED)
        assert collect(portal, {"employee_id": "E-1"}, op="delete_employee").error.code is (
            EvidenceErrorCode.POLICY_DENIED
        )
        assert portal.requests == []
