from pathlib import Path

import pytest

from basecognition.contracts.loader import (
    ContractLoadError,
    contract_digest,
    load_contract_file,
    load_contract_text,
)
from basecognition.models.contract import ContractTemplate

ROOT = Path(__file__).resolve().parents[3]
REFUND = ROOT / "registry/stripe/refund_completed.yaml"

MINIMAL = """
schema_version: 1
id: demo.thing_done
version: 1.0.0
claim_type: state_holds
inputs:
  key: {type: string}
evidence:
  - id: rec
    provider: demo
    connection: c
    operation: get
    parameters: {key: {ref: inputs.key}}
assertions:
  - id: exists
    scope: intent
    requires: [rec]
    expression: evidence.rec.key == inputs.key
"""


def test_load_bundled_refund_contract() -> None:
    c = load_contract_file(REFUND)
    assert isinstance(c, ContractTemplate)
    assert c.ref == "stripe.refund_completed@1.0.0"
    assert {a.scope.value for a in c.assertions} == {"action", "intent", "policy"}


def test_minimal_loads_and_digest_is_stable() -> None:
    a = load_contract_text(MINIMAL)
    b = load_contract_text(MINIMAL.replace("version: 1.0.0", "version: '1.0.0'"))
    assert contract_digest(a) == contract_digest(b)
    assert contract_digest(a).startswith("sha256:")


def test_digest_changes_with_content() -> None:
    a = load_contract_text(MINIMAL)
    b = load_contract_text(MINIMAL.replace("== inputs.key", "!= inputs.key"))
    assert contract_digest(a) != contract_digest(b)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (
            lambda s: s.replace("id: demo.thing_done", "id: demo.thing_done\nid: other.x"),
            "duplicate",
        ),
        (lambda s: s + "\nunknown_field: 1\n", "unknown_field"),
        (lambda s: s.replace("schema_version: 1", "schema_version: 2"), "schema_version"),
        (lambda s: s.replace("requires: [rec]", "requires: [nope]"), "unknown evidence"),
        (lambda s: s.replace("{ref: inputs.key}", "{ref: inputs.undeclared}"), "undeclared input"),
        (lambda s: s.replace("{ref: inputs.key}", "{ref: 'os.environ'}"), "ref"),
        (lambda s: s.replace("version: 1.0.0", "version: latest"), "version"),
        (lambda s: s.replace("claim_type: state_holds", "claim_type: vibes"), "claim_type"),
    ],
)
def test_invalid_contracts_rejected(mutation, message: str) -> None:
    with pytest.raises(ContractLoadError, match=message):
        load_contract_text(mutation(MINIMAL))


def test_yaml_tags_cannot_construct_python_objects() -> None:
    evil = MINIMAL + "\nlimitations: !!python/object/apply:os.system ['echo pwned']\n"
    with pytest.raises(ContractLoadError):
        load_contract_text(evil)


def test_json_rejects_duplicates_and_nan() -> None:
    with pytest.raises(ContractLoadError, match="duplicate"):
        load_contract_text('{"schema_version": 1, "schema_version": 1}', fmt="json")
    with pytest.raises(ContractLoadError, match="non-finite"):
        load_contract_text('{"schema_version": NaN}', fmt="json")


def test_non_mapping_rejected() -> None:
    with pytest.raises(ContractLoadError):
        load_contract_text("- a\n- b\n")


def test_oversized_rejected() -> None:
    with pytest.raises(ContractLoadError, match="size"):
        load_contract_text("a: '" + "x" * 300_000 + "'")
