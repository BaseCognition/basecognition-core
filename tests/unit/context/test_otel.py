from basecognition.context.otel import events_from_spans
from tests.conftest import CONTRACT, INTENT, refund
from tests.unit.runtime.test_service import AUTH, register

SPANS = [
    {"spanId": "a1", "name": "llm.chat", "attributes": {"gen_ai.system": "x"}},
    {
        "spanId": "b2",
        "startTimeUnixNano": "1795521660000000000",
        "attributes": [
            {"key": "gen_ai.tool.name", "value": {"stringValue": "stripe.refund"}},
            {
                "key": "gen_ai.tool.call.arguments",
                "value": {"stringValue": '{"payment_id": "pi_t", "amount_minor": 5000}'},
            },
            {"key": "gen_ai.tool.call.result", "value": {"stringValue": '{"refund_id": "re_1"}'}},
        ],
    },
]


def test_tool_spans_become_untrusted_events() -> None:
    events = events_from_spans(SPANS)
    assert len(events) == 1
    ev = events[0]
    assert ev["event_id"] == "otel-b2" and ev["operation"] == "stripe.refund"
    assert ev["arguments"] == {"payment_id": "pi_t", "amount_minor": 5000}
    assert ev["result_hint"] == {"refund_id": "re_1"} and ev["origin"] == "otel"


def test_otel_events_drive_action_checks_not_intent(harness) -> None:
    h = harness([refund("re_1", 5000)])
    register(h.service, principal=AUTH)
    for ev in events_from_spans(SPANS):
        h.service.ingest_event("t1", ev)
    r = h.service.verify("t1")
    scopes = {s.scope.value: s.status.value for s in r.outcomes[0].scopes}
    assert scopes == {"action": "VERIFIED", "intent": "FAILED", "policy": "NOT_ASSESSED"}
    assert CONTRACT and INTENT
