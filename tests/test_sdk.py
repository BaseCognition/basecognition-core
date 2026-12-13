"""The SDK against a fake BaseCognition API and a fake PMS that can drop writes."""

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

import basecognition as bc
from basecognition import sdk

SECRET = "test-secret"
RULES = [
    {
        "id": "modify_reservation",
        "tool": "modify_reservation",
        "applied": "record.check_in == action.args.check_in",
        "rechecks": [1, 2, 3],
    }
]


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.down = False
        self.searches: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        body = request.content
        expected = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        assert request.headers["x-bc-signature"] == expected
        assert request.headers["x-bc-key"] == "key1"
        payload = json.loads(body) if body else None
        self.calls.append((request.method, request.url.path, payload))
        if request.url.path.endswith("/searches"):
            return httpx.Response(200, json={"searches": self.searches})
        return httpx.Response(202, json={})

    def posted(self, path: str) -> list[Any]:
        return [p for m, u, p in self.calls if m == "POST" and u == path]


class FakePms:
    def __init__(self) -> None:
        self.reservations: dict[str, dict[str, Any]] = {"48213": {"check_in": "2027-01-10"}}
        self.drop_writes = False

    async def modify(self, reservation_id: str, check_in: str) -> dict[str, Any]:
        if not self.drop_writes:
            self.reservations[reservation_id]["check_in"] = check_in
        return {"status": "success"}


@pytest.fixture
async def setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    api, pms = FakeApi(), FakePms()
    sdk._verifiers.clear()
    sdk._searches.clear()

    @bc.verifier("modify_reservation")
    async def get_reservation(args: dict[str, Any], result: Any) -> dict[str, Any] | None:
        record = pms.reservations.get(args["reservation_id"])
        return {**record, "property_id": "hotel_lakeside"} if record else None

    @bc.search("late_checkout")
    def find_late_checkout(reservation_id: str) -> list[dict[str, Any]]:
        return []

    bc.init(
        f"key1.{SECRET}",
        endpoint="https://bc.test",
        agent="front-desk",
        rules=RULES,
        spool=tmp_path / "spool.jsonl",
        transport=httpx.MockTransport(api.handler),
        time_scale=0.001,
    )
    yield api, pms
    await bc.shutdown()


async def test_records_the_call_and_reads_once_when_confirmed(setup) -> None:  # type: ignore[no-untyped-def]
    api, pms = setup
    with bc.context(session_id="call-1", tenant="hotel_lakeside"):
        result = await pms.modify("48213", "2027-01-14")
        await bc.observe(
            "modify_reservation", {"reservation_id": "48213", "check_in": "2027-01-14"}, result
        )
    await bc.shutdown(wait=1)
    event = api.posted("/v1/events")[0]
    assert event["tenant"] == "hotel_lakeside" and event["session_id"] == "call-1"
    records = api.posted("/v1/records")
    assert len(records) == 1
    assert records[0]["record"] == {"check_in": "2027-01-14"}
    assert records[0]["property_id"] == "hotel_lakeside"


async def test_dropped_write_is_rechecked_until_the_last_attempt(setup) -> None:  # type: ignore[no-untyped-def]
    api, pms = setup
    pms.drop_writes = True
    result = await pms.modify("48213", "2027-01-14")
    await bc.observe(
        "modify_reservation", {"reservation_id": "48213", "check_in": "2027-01-14"}, result
    )
    await bc.shutdown(wait=1)
    records = api.posted("/v1/records")
    assert [r["attempt"] for r in records] == [0, 1, 2, 3]
    assert records[-1]["final"] is True


async def test_verify_before_return(setup) -> None:  # type: ignore[no-untyped-def]
    api, pms = setup

    @bc.action("modify_reservation", verify=True)
    async def modify_reservation(reservation_id: str, check_in: str) -> dict[str, Any]:
        return await pms.modify(reservation_id, check_in)

    assert (await modify_reservation("48213", "2027-01-14"))["verified"] is True
    pms.drop_writes = True
    assert (await modify_reservation("48213", "2027-02-01"))["verified"] == "pending"


async def test_tool_errors_are_recorded_and_raised(setup) -> None:  # type: ignore[no-untyped-def]
    api, _ = setup

    @bc.action("modify_reservation")
    async def broken(reservation_id: str) -> None:
        raise RuntimeError("pms down")

    with pytest.raises(RuntimeError):
        await broken("48213")
    await bc.shutdown(wait=1)
    assert api.posted("/v1/events")[0]["error"] == "RuntimeError"
    assert api.posted("/v1/records") == []


async def test_transcript_runs_requested_searches(setup) -> None:  # type: ignore[no-untyped-def]
    api, _ = setup
    api.searches = [{"id": "s1", "name": "late_checkout", "fields": {"reservation_id": "48140"}}]
    bc.transcript(
        "call-2", [{"role": "agent", "text": "I've added a 2pm checkout"}], tenant="hotel_lakeside"
    )
    await bc.shutdown(wait=1)
    assert api.posted("/v1/transcripts")[0]["session_id"] == "call-2"
    assert api.posted("/v1/searches/s1/result") == [{"matches": [], "error": None}]


async def test_spools_when_unreachable_and_resends_later(setup, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    api, _ = setup
    api.down = True
    await bc.observe("unknown_tool", {"x": 1}, None)
    assert sdk._client is not None
    await asyncio.wait(sdk._client._tasks, timeout=3)
    assert (tmp_path / "spool.jsonl").exists()
    api.down = False
    bc.session_end("call-3")
    await bc.shutdown(wait=1)
    assert len(api.posted("/v1/events")) == 1
    assert not (tmp_path / "spool.jsonl").exists()


async def test_personal_data_is_redacted_before_sending(setup) -> None:  # type: ignore[no-untyped-def]
    api, _ = setup
    await bc.observe("unknown_tool", {"email": "ana@example.com"}, None)
    await bc.shutdown(wait=1)
    assert api.posted("/v1/events")[0]["args"]["email"] == "[redacted]"
