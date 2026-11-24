import pytest

from basecognition.demos.migration import run_scenario, scenario_names
from basecognition.demos.pg import DemoUnavailable

EXPECTED = {
    "reconciled": "VERIFIED",
    "missing_rows": "FAILED",
    "same_count_wrong_values": "FAILED",
    "duplicate_keys": "FAILED",
    "unknown_watermark": "INCONCLUSIVE",
    "target_unreachable": "INCONCLUSIVE",
}


@pytest.fixture(scope="module", autouse=True)
def _pg_available():
    try:
        from basecognition.demos.pg import demo_postgres_dsn

        demo_postgres_dsn()
    except DemoUnavailable as exc:
        pytest.skip(str(exc))


def test_scenarios_listed() -> None:
    assert set(scenario_names()) == set(EXPECTED)


@pytest.mark.parametrize(("name", "status"), sorted(EXPECTED.items()))
def test_migration_scenarios(name: str, status: str) -> None:
    assert run_scenario(name).actual == status


def test_count_only_check_would_have_passed() -> None:
    r = run_scenario("same_count_wrong_values").receipt_json
    verdicts = {c["check_id"]: c["verdict"] for c in r["checks"]}
    assert verdicts["row_counts_match"] == "PASS"
    assert verdicts["row_contents_match"] == "FAIL"
    changed = next(c for c in r["checks"] if c["check_id"] == "row_contents_match")
    assert changed["observed"] == ["2", "5"]


def test_duplicate_keys_reported() -> None:
    r = run_scenario("duplicate_keys").receipt_json
    dup = next(c for c in r["checks"] if c["check_id"] == "no_duplicate_target_keys")
    assert dup["verdict"] == "FAIL" and dup["observed"] == ["1"]
