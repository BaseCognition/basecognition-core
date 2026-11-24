from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from basecognition.canonical import CanonicalizationError, canonical_bytes, digest


def test_key_order_does_not_matter() -> None:
    assert canonical_bytes({"b": 1, "a": 2}) == canonical_bytes({"a": 2, "b": 1})
    assert canonical_bytes({"b": 1, "a": 2}) == b'{"a":2,"b":1}'


def test_timestamps_normalized_to_utc_z() -> None:
    est = timezone(timedelta(hours=-5))
    a = datetime(2026, 11, 24, 7, 0, tzinfo=est)
    b = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
    assert canonical_bytes({"t": a}) == canonical_bytes({"t": b}) == b'{"t":"2026-11-24T12:00:00Z"}'
    assert canonical_bytes(datetime(2026, 1, 1, 0, 0, 0, 120000, tzinfo=UTC)) == (
        b'"2026-01-01T00:00:00.12Z"'
    )


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), Decimal("NaN"), datetime(2026, 1, 1)])  # noqa: DTZ001
def test_rejects_non_canonicalizable(bad: object) -> None:
    with pytest.raises(CanonicalizationError):
        canonical_bytes({"x": bad})


def test_decimal_as_string_and_digest_format() -> None:
    assert canonical_bytes(Decimal("10.50")) == b'"10.50"'
    d = digest({"a": 1})
    assert d.startswith("sha256:") and len(d) == 71


def test_non_string_keys_rejected() -> None:
    with pytest.raises(CanonicalizationError):
        canonical_bytes({1: "a"})
