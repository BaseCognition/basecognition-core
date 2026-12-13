from basecognition import Action, Read, Rule, Status, evaluate

REFUND = Rule.model_validate(
    {
        "id": "refund_payment",
        "tool": "refund_payment",
        "execution": "action.args.amount == asked.amount",
        "outcome": "record.amount == asked.amount",
        "applied": "record.amount == action.args.amount",
        "policy": [
            {
                "id": "refund_limit",
                "check": "action.args.amount <= 50000",
                "message": "Refunds over $500 need a manager",
            }
        ],
    }
)
ASKED = {"amount": 12000}


def act(amount: int = 12000) -> Action:
    return Action(tool="refund_payment", args={"amount": amount}, result={"status": "success"})


def test_confirmed_when_record_matches_everything() -> None:
    v = evaluate(REFUND, act(), Read(record={"amount": 12000}), asked=ASKED, said_done=True)
    assert v.status == Status.CONFIRMED
    assert (
        v.intent_vs_execution,
        v.intent_vs_outcome,
        v.execution_vs_outcome,
        v.claim_vs_outcome,
    ) == (True, True, True, True)


def test_said_done_but_nothing_recorded() -> None:
    v = evaluate(REFUND, act(), Read(record=None), asked=ASKED, said_done=True)
    assert v.status == Status.FAILED
    assert v.reasons == ["record_not_found", "said_done_not_done"]
    assert v.claim_vs_outcome is False


def test_missing_record_is_pending_while_rechecks_remain() -> None:
    v = evaluate(REFUND, act(), Read(record=None), asked=ASKED, said_done=True, final=False)
    assert v.status == Status.PENDING
    assert v.reasons == ["record_not_found"]


def test_wrong_action_matches_the_record_but_not_the_ask() -> None:
    v = evaluate(REFUND, act(5000), Read(record={"amount": 5000}), asked=ASKED)
    assert v.status == Status.FAILED
    assert v.intent_vs_execution is False
    assert v.execution_vs_outcome is True
    assert "wrong_action" in v.reasons


def test_without_intent_only_the_record_is_compared() -> None:
    v = evaluate(REFUND, act(), Read(record={"amount": 12000}))
    assert v.status == Status.CONFIRMED
    assert v.intent_vs_execution is None and v.intent_vs_outcome is None


def test_policy_failure() -> None:
    v = evaluate(REFUND, act(65000), Read(record={"amount": 65000}), asked={"amount": 65000})
    assert v.status == Status.FAILED
    assert v.reasons == ["policy:refund_limit"]


def test_wrong_property_is_never_confirmed() -> None:
    read = Read(record={"amount": 12000}, property_id="hotel_cedar")
    v = evaluate(REFUND, act(), read, asked=ASKED, expected_property="hotel_maple")
    assert v.status == Status.UNVERIFIABLE
    assert v.reasons == ["wrong_property"]


def test_failed_read_is_unverifiable() -> None:
    v = evaluate(REFUND, act(), Read(error="TimeoutError"))
    assert v.status == Status.UNVERIFIABLE
    assert v.reasons == ["read_failed"]


def test_broken_rule_is_unverifiable() -> None:
    rule = REFUND.model_copy(update={"applied": "record.missing_field == 1"})
    v = evaluate(rule, act(), Read(record={"amount": 12000}))
    assert v.status == Status.UNVERIFIABLE
    assert v.reasons == ["rule_error"]


def test_claim_is_false_when_record_misses_even_if_ask_was_vague() -> None:
    v = evaluate(REFUND, act(), Read(record={"amount": 0}), asked={}, said_done=True)
    assert v.claim_vs_outcome is False
    assert v.reasons == ["not_applied", "said_done_not_done"]


def test_write_that_landed_with_wrong_values_fails_without_waiting() -> None:
    v = evaluate(REFUND, act(5000), Read(record={"amount": 5000}), asked=ASKED, final=False)
    assert v.status == Status.FAILED
    assert v.reasons == ["wrong_action", "outcome_mismatch"]


def test_null_in_the_ask_means_not_stated() -> None:
    v = evaluate(REFUND, act(), Read(record={"amount": 12000}), asked={"amount": None})
    assert v.status == Status.CONFIRMED
    assert v.intent_vs_execution is None
