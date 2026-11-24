from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path

import pytest

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.demos.common import FixedClock, deterministic_ids
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.stripe_api import StripeFixtureAPI
from basecognition.runtime.service import VerificationService
from basecognition.storage.sqlite import SQLiteStore

_SEQ = itertools.count()
ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
ACCOUNT = "acct_test"
CONTRACT = "stripe.refund_completed@1.0.0"
INTENT = {
    "payment_id": "pi_t",
    "request_id": "req_t",
    "requested_amount_minor": 10000,
    "currency": "usd",
    "requested_at": "2026-11-24T12:00:00Z",
}


def refund(
    rid: str,
    amount: int = 10000,
    *,
    status: str = "succeeded",
    offset: int = 60,
    request_id: str | None = "req_t",
    payment: str = "pi_t",
) -> dict:
    return {
        "id": rid,
        "object": "refund",
        "amount": amount,
        "currency": "usd",
        "status": status,
        "created": int(T0.timestamp()) + offset,
        "payment_intent": payment,
        "metadata": {"request_id": request_id} if request_id else {},
    }


class Harness:
    count = 0

    def __init__(self, tmp_path: Path, refunds: list[dict] | None = None, **api_kwargs) -> None:
        self.clock = FixedClock(T0)
        self.api = StripeFixtureAPI({"account": ACCOUNT, "refunds": refunds or [], **api_kwargs})
        self.transports = FixtureTransports()
        self.transports.register("stripe_test", self.api.transport)
        Harness.count += 1
        self.db = str(tmp_path / f"bc{Harness.count}.db")
        self.service = self.make_service()

    def make_service(self, **conn_overrides) -> VerificationService:
        conn = {
            "connection_id": "payments_read",
            "provider_id": "stripe",
            "base_url": "https://api.stripe.com",
            "account_identity": ACCOUNT,
            "allowed_operations": ["find_refund_by_request", "list_refunds_for_request"],
            "allowed_hosts": ["api.stripe.com"],
            "transport": "fixture:stripe_test",
            **conn_overrides,
        }
        config = Config(store=self.db, connections=[ConnectionConfig(**conn)])
        return build_service(
            config,
            store=SQLiteStore(self.db),
            transports=self.transports,
            clock=self.clock,
            id_factory=deterministic_ids(f"t{Harness.count}s{next(_SEQ)}"),
        )


@pytest.fixture
def harness(tmp_path: Path):
    def make(refunds: list[dict] | None = None, **kw) -> Harness:
        return Harness(tmp_path, refunds, **kw)

    return make
