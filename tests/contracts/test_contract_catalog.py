"""Every bundled application contract against positive/negative/unavailable/stale fixtures."""

from pathlib import Path

import pytest

from basecognition.app import bundled_registry_path
from basecognition.contracts.loader import load_contract_file
from basecognition.models.contract import ContractTemplate
from tests.contracts.runner import load_suites, run_case

SUITES = load_suites()
CASES = [
    (name, case_name, suite, case)
    for name, suite in SUITES
    for case_name, case in suite["cases"].items()
]


@pytest.mark.parametrize(
    ("contract", "case_name", "suite", "case"), CASES, ids=[f"{c[0]}::{c[1]}" for c in CASES]
)
def test_contract_case(contract, case_name, suite, case, tmp_path: Path, request) -> None:
    dsn = None
    if "postgres" in suite.get("fixtures", {}):
        cluster = request.getfixturevalue("pg_cluster")
        dsn = _fresh_db(cluster, suite, case)
    if case["expected"] == "FAILED_REGISTRATION":
        from basecognition.runtime.service import ServiceError

        with pytest.raises(ServiceError):
            run_case(suite, case, tmp_path, pg_dsn=dsn)
        return
    receipt = run_case(suite, case, tmp_path, pg_dsn=dsn)
    assert receipt.status.value == case["expected"], (
        f"{contract}/{case_name}: got {receipt.status.value}; reasons="
        f"{[o.reason_codes for o in receipt.outcomes]}"
    )


def _fresh_db(cluster, suite, case) -> str:
    import itertools

    import psycopg

    from basecognition.demos.pg import with_dbname

    name = f"bc_case_{next(_COUNTER)}"
    with psycopg.connect(cluster.dsn, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    dsn = with_dbname(cluster.dsn, name)
    with psycopg.connect(dsn, autocommit=True) as c:
        for stmt in suite["fixtures"]["postgres"].get("setup", []) + case.get("sql", []):
            c.execute(stmt)
    _ = itertools
    return dsn


_COUNTER = iter(range(100_000))


def test_catalog_has_exactly_25_application_templates() -> None:
    root = bundled_registry_path()
    templates = [
        load_contract_file(p)
        for p in root.rglob("*.yaml")
        if "composites" not in p.parts and "examples" not in p.parts
    ]
    assert len(templates) == 25
    assert all(isinstance(t, ContractTemplate) for t in templates)


def test_every_template_has_required_case_categories() -> None:
    root = bundled_registry_path()
    covered = {s["contract"].split("@")[0]: s["cases"] for _, s in SUITES}
    for path in root.rglob("*.yaml"):
        if "composites" in path.parts or "examples" in path.parts:
            continue
        contract = load_contract_file(path)
        cases = covered.get(contract.id)
        assert cases, f"{contract.id} has no fixture cases"
        names = list(cases)
        assert any(n.startswith("positive") for n in names), contract.id
        assert any(n.startswith("negative") for n in names), contract.id
        assert any(n.startswith("unavailable") for n in names), contract.id
        assert any(n.startswith(("stale", "wrong_identity")) for n in names), contract.id
        assert any(c["expected"] == "VERIFIED" for c in cases.values()), contract.id
        assert all(
            c["expected"]
            in (
                "VERIFIED",
                "FAILED",
                "PENDING",
                "INCONCLUSIVE",
                "UNSUPPORTED",
                "FAILED_REGISTRATION",
            )
            for c in cases.values()
        ), contract.id
        assert all(
            c["expected"] != "VERIFIED" for n, c in cases.items() if not n.startswith("positive")
        ), contract.id
