"""Single-process local worker: polls due verification runs with leases (§8.3).

Restart-safe: runs live in SQLite with ``next_attempt_at`` and a lease; a crashed worker's lease
expires and another tick picks the run up. Terminal receipts are immutable. The worker only
collects evidence and evaluates; it never re-executes the original business action.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from basecognition.models.receipt import VerificationReceipt
from basecognition.runtime.service import VerificationService

log = logging.getLogger("basecognition.worker")


@dataclass
class TickResult:
    receipts: list[VerificationReceipt] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped_leased: int = 0


class Worker:
    def __init__(
        self,
        service: VerificationService,
        *,
        lease: timedelta = timedelta(minutes=2),
        batch: int = 20,
    ) -> None:
        self.service = service
        self.lease = lease
        self.batch = batch

    async def tick(self) -> TickResult:
        result = TickResult()
        now = self.service.clock()
        for run in self.service.store.due_runs(now, self.batch):
            run_id = str(run["run_id"])
            if not self.service.store.lease_run(run_id, now, now + self.lease):
                result.skipped_leased += 1
                continue
            try:
                result.receipts.append(await self.service.run_attempt(run_id))
            except Exception as exc:  # noqa: BLE001 - one bad run must not stop the worker
                log.warning("run %s attempt failed: %s", run_id, type(exc).__name__)
                result.errors.append(f"{run_id}: {type(exc).__name__}")
        return result

    async def run(self, *, idle_seconds: float = 5.0, max_ticks: int | None = None) -> int:
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            outcome = await self.tick()
            ticks += 1
            if not outcome.receipts and not outcome.errors:
                await asyncio.sleep(idle_seconds)
        return ticks
