import pytest

from basecognition.demos.pg import DemoUnavailable
from basecognition.demos.pr import run_scenario, scenario_names
from basecognition.providers.generic.command import sandbox_available

EXPECTED = {
    "ready_all_green": "VERIFIED",
    "regression_test_failed": "FAILED",
    "protected_tests_removed": "FAILED",
    "stale_green_other_sha": "FAILED",
    "missing_required_check": "FAILED",
    "pr_not_task_linked": "INCONCLUSIVE",
    "pr_not_visible": "INCONCLUSIVE",
    "sandboxed_fix_passes": "VERIFIED",
    "sandboxed_fix_removed_test": "FAILED",
}
SANDBOXED = {"sandboxed_fix_passes", "sandboxed_fix_removed_test"}


def test_scenarios_listed() -> None:
    assert set(scenario_names()) == set(EXPECTED)


@pytest.mark.parametrize(("name", "status"), sorted(EXPECTED.items()))
def test_pr_scenarios(name: str, status: str) -> None:
    if name in SANDBOXED and not sandbox_available():
        with pytest.raises(DemoUnavailable):
            run_scenario(name)
        return
    assert run_scenario(name).actual == status


def _child(receipt: dict, outcome_id: str) -> dict:
    return next(o for o in receipt["outcomes"] if o["outcome_id"] == outcome_id)


def test_composite_keeps_child_statuses_visible() -> None:
    r = run_scenario("regression_test_failed").receipt_json
    assert _child(r, "pull_request")["status"] == "VERIFIED"
    assert _child(r, "required_checks")["status"] == "FAILED"
    assert _child(r, "regression_suite")["status"] == "FAILED"
    assert r["coverage"]["display_label"].startswith("PARTIALLY_VERIFIED")


def test_stale_green_results_rejected() -> None:
    r = run_scenario("stale_green_other_sha").receipt_json
    checks = _child(r, "required_checks")
    assert checks["status"] == "FAILED"
    missing = next(c for c in r["checks"] if c["check_id"] == "all_required_checks_present")
    assert missing["observed"] == ["ci/build", "ci/regression"]


def test_removed_protected_test_reported() -> None:
    r = run_scenario("protected_tests_removed").receipt_json
    present = next(c for c in r["checks"] if c["check_id"] == "protected_tests_present")
    assert present["verdict"] == "FAIL"
    assert present["observed"] == [
        "protected_tests.test_regression::test_divide_by_zero_returns_none"
    ]
