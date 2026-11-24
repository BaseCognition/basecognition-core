import pytest

from basecognition.models.common import OutcomeStatus
from tests.conftest import CONTRACT, INTENT, refund
from tests.unit.runtime.test_service import AUTH, event, register


def run(h, **kw):
    register(h.service, **kw)
    event(h.service)
    return h.service.verify("t1")


def errors(r) -> list[str]:
    return [e.error for e in r.evidence if e.error]


def test_pagination_reads_all_pages(harness) -> None:
    refunds = [refund(f"re_other_{i}", request_id=f"req_{i}", offset=100 + i) for i in range(5)]
    refunds.append(refund("re_target", offset=50))
    h = harness(refunds, page_size=2)
    r = run(h)
    assert r.status is OutcomeStatus.VERIFIED
    assert sum(1 for x in h.api.requests if x == "GET /v1/refunds") >= 6


def test_account_mismatch_rejected(harness) -> None:
    h = harness([refund("re_1")], account="acct_someone_else")
    r = run(h)
    assert r.status is not OutcomeStatus.VERIFIED
    assert any("forbidden" in e for e in errors(r))


@pytest.mark.parametrize(
    ("status", "code", "verdict"),
    [
        (401, "unauthorized", OutcomeStatus.INCONCLUSIVE),
        (403, "forbidden", OutcomeStatus.INCONCLUSIVE),
        (429, "rate_limited", OutcomeStatus.PENDING),
        (503, "unavailable", OutcomeStatus.PENDING),
    ],
)
def test_http_errors_mapped(harness, status, code, verdict) -> None:
    h = harness([refund("re_1")], failure={"status": status})
    r = run(h)
    assert r.status is verdict
    assert any(code in e for e in errors(r))


def test_missing_credentials_is_unauthorized(harness) -> None:
    h = harness([refund("re_1")])
    h.service = h.make_service(secret="env:BC_TEST_MISSING_SECRET")
    r = run(h)
    assert r.status is OutcomeStatus.INCONCLUSIVE
    assert any("unauthorized" in e for e in errors(r))


def test_unknown_status_is_schema_mismatch(harness) -> None:
    h = harness([{**refund("re_1"), "status": "teleported"}])
    r = run(h)
    assert r.status is OutcomeStatus.INCONCLUSIVE
    assert any("schema_mismatch" in e for e in errors(r))


def test_float_amount_is_schema_mismatch(harness) -> None:
    h = harness([{**refund("re_1"), "amount": 100.0}])
    assert run(h).status is OutcomeStatus.INCONCLUSIVE


def test_refund_on_other_payment_not_used(harness) -> None:
    h = harness([refund("re_1", payment="pi_other")])
    r = run(h)
    assert r.status is OutcomeStatus.PENDING  # nothing on this payment yet


def test_unlinked_refund_is_correlation_unestablished(harness) -> None:
    h = harness([refund("re_1", request_id=None)])
    r = run(h)
    assert any("correlation_unestablished" in e for e in errors(r))
    assert r.status is OutcomeStatus.INCONCLUSIVE


def test_operation_not_allowlisted_on_connection(harness) -> None:
    h = harness([refund("re_1")])
    h.service = h.make_service(allowed_operations=["list_refunds_for_request"])
    r = run(h)
    assert any("policy_denied" in e for e in errors(r))
    assert r.status is OutcomeStatus.INCONCLUSIVE


def test_host_not_allowlisted(harness) -> None:
    h = harness([refund("re_1")])
    h.service = h.make_service(allowed_hosts=["example.com"])
    r = run(h)
    assert all("policy_denied" in e for e in errors(r))
    assert h.api.requests == []


def test_fixture_api_is_read_only(harness) -> None:
    import httpx

    h = harness([refund("re_1")])
    resp = h.api.handle(httpx.Request("POST", "https://api.stripe.com/v1/refunds"))
    assert resp.status_code == 405


def test_contract_ref_constant() -> None:
    assert CONTRACT.endswith("@1.0.0") and INTENT["currency"] == "usd" and AUTH
