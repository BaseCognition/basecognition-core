"""Protected regression suite for the demo sample repository (lives outside the repo)."""

from calc import safe_divide


def test_divide_by_zero_returns_none():
    assert safe_divide(1, 0) is None


def test_regular_division():
    assert safe_divide(6, 3) == 2
