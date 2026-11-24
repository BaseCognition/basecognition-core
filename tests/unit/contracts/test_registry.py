import pytest

from basecognition.app import bundled_registry_path
from basecognition.contracts.loader import load_contract_text
from basecognition.contracts.registry import ContractRegistry, RegistryError, UnsupportedOperation
from basecognition.models.common import ContractStatus
from basecognition.storage.sqlite import SQLiteStore
from tests.unit.contracts.test_loader import MINIMAL


def reg() -> ContractRegistry:
    r = ContractRegistry(SQLiteStore(":memory:"))
    r.load_bundled(bundled_registry_path())
    return r


def test_bundled_are_approved_and_resolvable() -> None:
    r = reg()
    entry = r.resolve_runnable("stripe.refund_completed@1.0.0")
    assert entry.status is ContractStatus.APPROVED and entry.source.startswith("bundled:")
    assert r.resolve_alias(provider="stripe", operation="refund").ref == entry.ref


def test_drafts_never_run_and_require_validation_before_approval() -> None:
    r = reg()
    r.add(load_contract_text(MINIMAL))
    with pytest.raises(UnsupportedOperation):
        r.resolve_runnable("demo.thing_done@1.0.0")
    with pytest.raises(RegistryError, match="draft to approved"):
        r.transition("demo.thing_done@1.0.0", ContractStatus.APPROVED, actor="x")
    r.transition("demo.thing_done@1.0.0", ContractStatus.VALIDATED, actor="x")
    r.transition("demo.thing_done@1.0.0", ContractStatus.APPROVED, actor="admin", reason="ok")
    assert r.resolve_runnable("demo.thing_done@1.0.0").runnable
    audit = r.audit("demo.thing_done@1.0.0")
    assert [a["action"] for a in audit] == ["validated", "approved"]


def test_duplicate_version_with_different_content_conflicts() -> None:
    r = reg()
    r.add(load_contract_text(MINIMAL))
    r.add(load_contract_text(MINIMAL))  # identical: fine
    with pytest.raises(RegistryError, match="different digest"):
        r.add(load_contract_text(MINIMAL.replace("== inputs.key", "!= inputs.key")))


def test_revoked_is_terminal() -> None:
    r = reg()
    ref = "stripe.refund_completed@1.0.0"
    r.transition(ref, ContractStatus.REVOKED, actor="admin")
    with pytest.raises(RegistryError):
        r.transition(ref, ContractStatus.APPROVED, actor="admin")
    with pytest.raises(UnsupportedOperation):
        r.resolve_alias(provider="stripe", operation="refund")


def test_no_fuzzy_alias_matching() -> None:
    r = reg()
    for op in ["Refund", "refunds", "refund ", "stripe.refund"]:
        with pytest.raises(UnsupportedOperation):
            r.resolve_alias(provider="stripe", operation=op)


def test_unpinned_reference_rejected() -> None:
    with pytest.raises(RegistryError, match="pinned"):
        reg().get_ref("stripe.refund_completed")
