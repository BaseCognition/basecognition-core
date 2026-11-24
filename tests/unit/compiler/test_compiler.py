import copy

import pytest

from basecognition.compiler.compiler import CompileRequest, Requirement, compile_contract
from basecognition.compiler.service import compile_and_register
from basecognition.contracts.loader import parse_document
from basecognition.demos import compiler as demo
from basecognition.demos.common import DATA_DIR
from basecognition.llm.adapter import FakeModelAdapter
from basecognition.models.common import ContractStatus
from basecognition.runtime.service import ServiceError
from basecognition.security.roles import AuthorizationError, Principal, Role

OPENAPI = parse_document((DATA_DIR / "compiler/purchase_orders.openapi.yaml").read_text())
REQUEST = parse_document((DATA_DIR / "compiler/compile_request.yaml").read_text())
PROPOSALS = parse_document((DATA_DIR / "compiler/model_proposals.yaml").read_text())
ADMIN = Principal(name="admin", role=Role.ADMIN, namespaces=frozenset({"*"}))


def req(**over) -> CompileRequest:
    return CompileRequest.model_validate({**REQUEST, "openapi": OPENAPI, **over})


def test_deterministic_mode_without_model() -> None:
    reqs = [Requirement(**r) for r in PROPOSALS["good"]["requirements"]]
    report = compile_contract(
        req(
            requirements=reqs,
            task_key_field="data.metadata.request_id",
            time_field="data.created_at",
        )
    )
    assert report.ok and report.method == "deterministic"
    assert report.contract["claim_type"] == "execution_correlated"
    assert all(f.caught for f in report.faults) and len(report.faults) == 8


def test_offline_without_requirements_or_model_reports_gap() -> None:
    report = compile_contract(req())
    assert not report.ok and "no model configured" in report.errors[0]


def test_model_proposal_validated_and_gaps_reported() -> None:
    report = compile_contract(req(), adapter=FakeModelAdapter({"compile": PROPOSALS["good"]}))
    assert report.ok and report.model_id == "fake-model/1"
    assert report.unsupported_requirements and "Budget" in report.unsupported_requirements[0]
    assert any("Not verified" in x for x in report.contract["limitations"])


def test_write_operation_never_becomes_evidence() -> None:
    report = compile_contract(
        req(operation_id="approvePurchaseOrder"),
        adapter=FakeModelAdapter({"compile": PROPOSALS["good"]}),
    )
    assert not report.ok and report.stage == "inspect" and "not a read" in report.errors[0]


def test_injected_or_malicious_fields_rejected() -> None:
    report = compile_contract(req(), adapter=FakeModelAdapter({"compile": PROPOSALS["injected"]}))
    assert not report.ok and report.stage == "build"
    assert any("not in the documented response schema" in e for e in report.errors)


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x; drop", "field": "data.status", "op": "eq", "value": "approved"},
        {"id": "ok_id", "field": "data.status", "op": "eq", "input": "inputs.x"},
        {"id": "ok_id", "field": "data.status", "op": "eq"},
    ],
)
def test_unsafe_identifiers_and_incomplete_requirements_rejected(bad) -> None:
    report = compile_contract(req(requirements=[Requirement(**bad)]))
    assert not report.ok


def test_weakened_rules_caught_by_fixtures_and_faults() -> None:
    report = compile_contract(req(), adapter=FakeModelAdapter({"compile": PROPOSALS["weakened"]}))
    assert not report.ok
    assert any("not caught" in e for e in report.errors)


def test_developer_fixtures_required() -> None:
    reqs = [Requirement(**r) for r in PROPOSALS["good"]["requirements"]]
    report = compile_contract(req(requirements=reqs, fixtures=[]))
    assert not report.ok and "fixtures are required" in report.errors[0]


def test_invalid_model_output_is_safe() -> None:
    report = compile_contract(req(), adapter=FakeModelAdapter({"compile": "{not json"}))
    assert not report.ok and report.stage == "propose"


def test_register_never_approves_and_requires_admin(harness) -> None:
    h = harness()
    h.service.model_adapter = FakeModelAdapter({"compile": PROPOSALS["good"]})
    with pytest.raises(AuthorizationError):
        compile_and_register(h.service, req(), principal=Principal(name="a", role=Role.AGENT))
    report = compile_and_register(h.service, req(), principal=ADMIN)
    entry = h.service.registry.get_ref(f"{report.contract['id']}@{report.contract['version']}")
    assert entry.status is ContractStatus.VALIDATED and not entry.runnable
    with pytest.raises(ServiceError, match="unsupported"):
        h.service.register_task(task_id="t", contract=entry.ref, principal=ADMIN)


def test_failed_compile_registers_draft_only(harness) -> None:
    h = harness()
    h.service.model_adapter = FakeModelAdapter({"compile": PROPOSALS["weakened"]})
    report = compile_and_register(h.service, req(), principal=ADMIN)
    entry = h.service.registry.get_ref(f"{report.contract['id']}@{report.contract['version']}")
    assert entry.status is ContractStatus.DRAFT


def test_model_sees_only_minimized_redacted_inputs() -> None:
    fake = FakeModelAdapter({"compile": PROPOSALS["good"]})
    doc = copy.deepcopy(REQUEST)
    doc["business_requirements"] += " token=sk_live_abcdefghijklmnop"
    compile_contract(CompileRequest.model_validate({**doc, "openapi": OPENAPI}), adapter=fake)
    sent = fake.calls[0].user
    assert "sk_live_abcdefghijklmnop" not in sent and "fixtures" not in sent


@pytest.mark.parametrize(
    ("name", "expected"), [(n, demo.SCENARIOS[n]["expected"]) for n in demo.scenario_names()]
)
def test_compiler_demo(name: str, expected: str) -> None:
    assert demo.run_scenario(name).actual == expected
