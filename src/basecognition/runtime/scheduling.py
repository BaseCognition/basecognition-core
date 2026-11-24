"""Deterministic scheduling policy for evidence polling (never action retries)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

MAX_BACKOFF = timedelta(hours=1)


def deterministic_jitter(run_id: str, attempt: int, spread: timedelta) -> timedelta:
    """Stable pseudo-random jitter in [0, spread) derived from the run id and attempt."""
    if spread <= timedelta(0):
        return timedelta(0)
    h = int(hashlib.sha256(f"{run_id}:{attempt}".encode()).hexdigest()[:8], 16)
    return timedelta(seconds=(h % max(1, int(spread.total_seconds() * 1000))) / 1000)


def next_attempt_at(
    *,
    now: datetime,
    deadline: datetime,
    poll_interval: timedelta,
    attempt: int,
    run_id: str,
    rate_limited: bool,
) -> datetime:
    """Next evidence poll time.

    Normal polling uses the contract's interval. When the source rate-limited us, back off
    exponentially (bounded) with jitter. Never schedule past the deadline: the final attempt
    happens at the deadline so a terminal receipt is always produced.
    """
    if rate_limited:
        base = min(poll_interval * (2 ** min(attempt, 12)), MAX_BACKOFF)
        delay = base + deterministic_jitter(run_id, attempt, base / 4)
    else:
        delay = poll_interval
    return min(now + delay, deadline) if now < deadline else now
