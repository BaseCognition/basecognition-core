from basecognition import Commitment, CommitmentStatus, Status, evaluate_commitment
from basecognition.receipts import receipt, verify_chain
from basecognition.redact import MASK, redact

LATE = Commitment(
    text="I've added a 2pm checkout",
    action_type="late_checkout",
    fields={"reservation_id": "48140"},
)


def test_promise_with_confirmed_action_is_fulfilled() -> None:
    assert (
        evaluate_commitment(
            LATE, matched_action_status=Status.CONFIRMED, search_matches=None, deadline_passed=True
        )
        == CommitmentStatus.FULFILLED
    )


def test_promise_with_failed_action() -> None:
    assert (
        evaluate_commitment(
            LATE, matched_action_status=Status.FAILED, search_matches=None, deadline_passed=True
        )
        == CommitmentStatus.ACTION_FAILED
    )


def test_promise_done_by_staff_is_found_by_search() -> None:
    assert (
        evaluate_commitment(
            LATE, matched_action_status=None, search_matches=[{"id": "T-1"}], deadline_passed=True
        )
        == CommitmentStatus.DONE_OUTSIDE_AGENT
    )


def test_promise_never_attempted_after_deadline() -> None:
    assert (
        evaluate_commitment(
            LATE, matched_action_status=None, search_matches=[], deadline_passed=True
        )
        == CommitmentStatus.NOT_ATTEMPTED
    )
    assert (
        evaluate_commitment(
            LATE, matched_action_status=None, search_matches=[], deadline_passed=False
        )
        == CommitmentStatus.PENDING
    )


def test_receipt_chain_detects_edits() -> None:
    first = receipt(
        action_id="a1",
        rule_id="r",
        rule_version=1,
        verdict={"status": "confirmed"},
        evidence={"amount": 1},
        evidence_source="customer_read",
        prev_hash=None,
    )
    second = receipt(
        action_id="a2",
        rule_id="r",
        rule_version=1,
        verdict={"status": "failed"},
        evidence={},
        evidence_source="customer_read",
        prev_hash=first["hash"],
    )
    assert verify_chain([first, second])
    edited = {**second, "verdict": {"status": "confirmed"}}
    assert not verify_chain([first, edited])


def test_redact_masks_personal_data_but_keeps_ids_and_dates() -> None:
    value = redact(
        {
            "card": "4242 4242 4242 4242",
            "note": "email ana@example.com or call 612-555-0199",
            "intl": "+447700900123",
            "reservation_id": "48213",
            "check_in": "2027-01-14",
            "amount": 12000,
        }
    )
    assert value["card"] == MASK
    assert value["note"] == f"email {MASK} or call {MASK}"
    assert value["intl"] == MASK
    assert value["reservation_id"] == "48213"
    assert value["check_in"] == "2027-01-14"
    assert value["amount"] == 12000


def test_ids_and_non_card_digit_runs_are_kept() -> None:
    from basecognition.redact import redact_payload

    payload = redact_payload(
        {
            "session_id": "sim-1797192000-001",
            "args": {"booking": "1797192000123456", "card": "4111 1111 1111 1111"},
        }
    )
    assert payload["session_id"] == "sim-1797192000-001"
    assert payload["args"]["booking"] == "1797192000123456"
    assert payload["args"]["card"] == MASK
