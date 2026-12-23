"""Offline pricing contract: flat rates, Decimal math, no network or secrets."""
from decimal import Decimal

import pytest

from optimizer.pricing import quote

RATES = {"input": "2", "cached": "0.5", "output": "4"}


def test_hand_calculation_cache_counted_once():
    usage = {"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200}
    # 600 fresh * 2 + 400 cached * 0.5 + 200 output * 4, all per million.
    assert quote(usage, RATES) == Decimal("0.0022")


def test_cache_boundaries():
    def cost(input_tokens, cache_read_tokens, output_tokens):
        return quote({"input_tokens": input_tokens,
                      "cache_read_tokens": cache_read_tokens,
                      "output_tokens": output_tokens}, RATES)

    assert cost(1000, 0, 0) == Decimal("0.002")
    assert cost(1000, 1000, 0) == Decimal("0.0005")
    assert cost(0, 0, 0) == Decimal(0)


@pytest.mark.parametrize("usage,rates", [
    ({"input_tokens": 1000, "output_tokens": 200}, RATES),  # missing measurement
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     {"input": "2", "output": "4"}),  # missing rate
    ({"input_tokens": None, "cache_read_tokens": 400, "output_tokens": 200}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     {"input": "2", "cached": None, "output": "4"}),
    ("not a dict", RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200}, "not a dict"),
])
def test_unknown_returns_none(usage, rates):
    assert quote(usage, rates) is None


@pytest.mark.parametrize("usage,rates", [
    ({"input_tokens": 1000, "cache_read_tokens": 400,
      "cache_write_tokens": 100, "output_tokens": 200}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     dict(RATES, cache_write="1")),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     dict(RATES, tiers={"0-1M": "2"})),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     {"input": {"0-1M": "2", "1M+": "1"}, "cached": "0.5", "output": "4"}),
    ({"input_tokens": 1000, "cache_read_tokens": [400, 100], "output_tokens": 200}, RATES),
])
def test_unknown_billing_dimensions_return_none(usage, rates):
    assert quote(usage, rates) is None


@pytest.mark.parametrize("usage,rates", [
    ({"input_tokens": -1, "cache_read_tokens": 0, "output_tokens": 0}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": -200}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     dict(RATES, output="-4")),
])
def test_negative_raises(usage, rates):
    with pytest.raises(ValueError):
        quote(usage, rates)


@pytest.mark.parametrize("usage,rates", [
    ({"input_tokens": "NaN", "cache_read_tokens": 0, "output_tokens": 0}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": float("inf"), "output_tokens": 0}, RATES),
    ({"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 200},
     dict(RATES, input="Infinity")),
])
def test_non_finite_raises(usage, rates):
    with pytest.raises(ValueError):
        quote(usage, rates)


def test_cache_greater_than_input_raises():
    usage = {"input_tokens": 400, "cache_read_tokens": 500, "output_tokens": 200}
    with pytest.raises(ValueError):
        quote(usage, RATES)
