import pytest

from basecognition.demos import offboarding, support
from basecognition.demos.pg import DemoUnavailable

SUPPORT = {
    "replacement_created_shipping_pending": "VERIFIED",
    "replacement_created_and_shipped": "VERIFIED",
    "ticket_closed_no_replacement": "FAILED",
    "replacement_wrong_item": "FAILED",
    "replacement_charged_customer": "FAILED",
    "ticket_still_open": "FAILED",
    "helpdesk_unavailable": "INCONCLUSIVE",
    "ai_intent_from_transcript": "VERIFIED",
}
OFFBOARDING = {
    "fully_revoked": "VERIFIED",
    "one_app_still_granted": "FAILED",
    "database_grant_remaining": "FAILED",
    "already_disabled_before_task": "FAILED",
    "selector_drift": "INCONCLUSIVE",
    "portal_unreachable": "INCONCLUSIVE",
}


def _outcome(r: dict, oid: str) -> dict:
    return next(o for o in r["outcomes"] if o["outcome_id"] == oid)


@pytest.mark.parametrize(("name", "status"), sorted(SUPPORT.items()))
def test_support_scenarios(name: str, status: str) -> None:
    assert support.run_scenario(name).actual == status


def test_support_shipping_pending_is_separated_from_replacement() -> None:
    r = support.run_scenario("replacement_created_shipping_pending").receipt_json
    assert _outcome(r, "replacement")["status"] == "VERIFIED"
    shipment = _outcome(r, "shipment")
    assert shipment["status"] == "PENDING" and shipment["required"] is False
    assert r["status"] == "VERIFIED"
    assert any("delivery" in x for x in r["limitations"])


def test_support_unauthorized_charge_is_a_policy_failure() -> None:
    r = support.run_scenario("replacement_charged_customer").receipt_json
    scopes = {s["scope"]: s["status"] for s in _outcome(r, "replacement")["scopes"]}
    assert scopes["policy"] == "FAILED" and scopes["intent"] == "VERIFIED"


def test_transcript_is_fixture() -> None:
    assert "synthetic transcript" in support.transcript()


@pytest.mark.parametrize(("name", "status"), sorted(OFFBOARDING.items()))
def test_offboarding_scenarios(name: str, status: str) -> None:
    try:
        result = offboarding.run_scenario(name)
    except DemoUnavailable as exc:
        pytest.skip(str(exc))
    assert result.actual == status


def test_offboarding_names_the_system_still_granted() -> None:
    try:
        r = offboarding.run_scenario("one_app_still_granted").receipt_json
    except DemoUnavailable as exc:
        pytest.skip(str(exc))
    check = next(c for c in r["checks"] if c["check_id"] == "required_systems_revoked")
    assert check["observed"] == ["git"]


def test_ai_variant_labels_derivation_and_uses_no_model_for_verification() -> None:
    r = support.run_scenario("ai_intent_from_transcript").receipt_json
    assert {o["intent_origin"]["kind"] for o in r["outcomes"]} == {"ai_extracted"}
    assert any("extracted by a model" in x for x in r["limitations"])
    assert r["method"] == "DETERMINISTIC"
