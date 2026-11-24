import pytest
from typer.testing import CliRunner

from basecognition.cli.main import app
from basecognition.demos.refund import run_scenario, scenario_names

EXPECTED = {
    "correct_full_refund": "VERIFIED",
    "partial_amount_mismatch": "FAILED",
    "stale_old_refund": "FAILED",
    "duplicate_refunds": "FAILED",
    "pending_refund": "PENDING",
    "processor_unavailable": "INCONCLUSIVE",
    "uncorrelated_refund": "INCONCLUSIVE",
    "post_hoc_without_intent": "INCONCLUSIVE",
}


def test_all_scenarios_present() -> None:
    assert set(scenario_names()) == set(EXPECTED)


@pytest.mark.parametrize(("name", "status"), sorted(EXPECTED.items()))
def test_scenario_status(name: str, status: str) -> None:
    result = run_scenario(name)
    assert result.actual == status
    assert "Fixture evidence; not a live system." in result.receipt_json["limitations"]


def _scopes(receipt: dict) -> dict[str, str]:
    return {s["scope"]: s["status"] for s in receipt["outcomes"][0]["scopes"]}


def test_ac05_refund_mismatch_action_verified_intent_failed() -> None:
    r = run_scenario("partial_amount_mismatch").receipt_json
    assert _scopes(r) == {"action": "VERIFIED", "intent": "FAILED", "policy": "NOT_ASSESSED"}
    assert r["status"] == "FAILED"
    check = next(c for c in r["checks"] if c["check_id"] == "requested_amount_matches")
    assert (check["expected"], check["observed"], check["verdict"]) == (10000, 5000, "FAIL")


def test_post_hoc_action_verified_but_intent_unassessed() -> None:
    r = run_scenario("post_hoc_without_intent").receipt_json
    # Without a trusted task key the processor record cannot be correlated at all.
    assert r["status"] == "INCONCLUSIVE"
    assert _scopes(r)["intent"] in ("INCONCLUSIVE", "NOT_ASSESSED")
    assert any("not supplied by an authorized caller" in x for x in r["limitations"])


def test_stale_record_rejected_and_agent_hint_not_corroborated() -> None:
    r = run_scenario("stale_old_refund").receipt_json
    reasons = {x["reason"] for e in r["evidence"] for x in e["rejected"] if x["id"] == "re_old_042"}
    assert "created_before_task" in reasons
    assert "agent_hint_not_corroborated" in reasons
    assert "expected_record_absent" in r["outcomes"][0]["reason_codes"]


def test_duplicate_fails_policy_only() -> None:
    r = run_scenario("duplicate_refunds").receipt_json
    assert _scopes(r) == {"action": "VERIFIED", "intent": "VERIFIED", "policy": "FAILED"}


def test_pending_is_interim_receipt() -> None:
    r = run_scenario("pending_refund").receipt_json
    assert r["status"] == "PENDING" and r["final"] is False


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        ("correct_full_refund", 0),
        ("partial_amount_mismatch", 1),
        ("pending_refund", 3),
        ("processor_unavailable", 4),
    ],
)
def test_cli_exit_codes(scenario: str, code: int) -> None:
    result = CliRunner().invoke(app, ["demo", "refund", "--scenario", scenario])
    assert result.exit_code == code, result.output
    assert "[FIXTURE]" in result.output


def test_cli_unknown_demo_is_usage_error() -> None:
    assert CliRunner().invoke(app, ["demo", "nope"]).exit_code == 2
