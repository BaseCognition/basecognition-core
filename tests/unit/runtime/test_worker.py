import asyncio
from datetime import timedelta

from basecognition.models.common import OutcomeStatus
from basecognition.runtime.scheduling import deterministic_jitter, next_attempt_at
from basecognition.runtime.worker import Worker
from tests.conftest import T0, refund
from tests.unit.runtime.test_service import event, register


def tick(worker):
    return asyncio.run(worker.tick())


def test_worker_picks_up_due_pending_run(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    first = h.service.verify("t1")
    assert first.status is OutcomeStatus.PENDING
    w = Worker(h.service)
    assert tick(w).receipts == []  # not yet due (poll interval 30s)
    h.api.refunds[0]["status"] = "succeeded"
    h.clock.advance(timedelta(seconds=31))
    out = tick(w)
    assert [r.status for r in out.receipts] == [OutcomeStatus.VERIFIED]
    h.clock.advance(timedelta(minutes=5))
    assert tick(w).receipts == []  # completed runs are never re-polled


def test_lease_prevents_double_processing(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    run_id = h.service.verify("t1").run_id
    h.clock.advance(timedelta(seconds=31))
    now = h.clock()
    assert h.service.store.lease_run(run_id, now, now + timedelta(minutes=2))
    out = tick(Worker(h.service))
    assert out.receipts == [] and out.skipped_leased == 0  # leased runs are not even due


def test_crashed_attempt_recovered_after_lease_expiry(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    run_id = h.service.verify("t1").run_id
    h.clock.advance(timedelta(seconds=31))
    now = h.clock()
    # Simulate a worker that leased the run, began an attempt and crashed.
    h.service.store.lease_run(run_id, now, now + timedelta(minutes=2))
    h.service.store.begin_attempt(run_id, now)
    h.api.refunds[0]["status"] = "succeeded"
    h.clock.advance(timedelta(minutes=3))
    out = tick(Worker(h.service))
    assert [r.status for r in out.receipts] == [OutcomeStatus.VERIFIED]
    assert out.receipts[0].attempt == 3


def test_deadline_produces_terminal_receipt(harness) -> None:
    h = harness([refund("re_1", status="pending")])
    register(h.service)
    event(h.service)
    h.service.verify("t1")
    w = Worker(h.service)
    h.clock.advance(timedelta(hours=25))
    out = tick(w)
    assert out.receipts[0].final and out.receipts[0].status is OutcomeStatus.INCONCLUSIVE


def test_rate_limited_backoff_is_bounded_and_deterministic() -> None:
    deadline = T0 + timedelta(hours=24)
    poll = timedelta(seconds=30)
    times = [
        next_attempt_at(
            now=T0, deadline=deadline, poll_interval=poll, attempt=a, run_id="r", rate_limited=True
        )
        - T0
        for a in range(1, 15)
    ]
    assert times == sorted(times) or max(times) <= timedelta(hours=1, minutes=15)
    assert times[0] >= timedelta(seconds=60)
    assert max(times) <= timedelta(hours=1, minutes=15)
    again = next_attempt_at(
        now=T0, deadline=deadline, poll_interval=poll, attempt=3, run_id="r", rate_limited=True
    )
    assert again - T0 == times[2]


def test_never_scheduled_past_deadline() -> None:
    deadline = T0 + timedelta(seconds=10)
    t = next_attempt_at(
        now=T0,
        deadline=deadline,
        poll_interval=timedelta(minutes=5),
        attempt=1,
        run_id="r",
        rate_limited=False,
    )
    assert t == deadline


def test_jitter_within_spread() -> None:
    for a in range(50):
        j = deterministic_jitter("run", a, timedelta(seconds=8))
        assert timedelta(0) <= j < timedelta(seconds=8)


def test_rate_limited_source_schedules_backoff(harness) -> None:
    h = harness([refund("re_1")], failure={"status": 429})
    register(h.service)
    event(h.service)
    r = h.service.verify("t1")
    assert r.status is OutcomeStatus.PENDING
    run = h.service.get_run(r.run_id)
    assert run["next_attempt_at"] > "2026-11-24T12:00:30Z"
