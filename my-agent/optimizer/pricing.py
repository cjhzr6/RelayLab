"""Offline flat-rate token pricing. Decimal only; no network, no price guessing."""
from decimal import Decimal, InvalidOperation, localcontext

USAGE_KEYS = ("input_tokens", "cache_read_tokens", "output_tokens")
RATE_KEYS = ("input", "cached", "output")
_MILLION = Decimal(1000000)


def _scalar(value):
    """Return ("value", Decimal) for a finite non-negative scalar.

    None and structured values describe a billing dimension this module cannot
    price (e.g. a tier table), so they are reported as "unknown" to the caller.
    Negative, non-finite and unparseable numbers are hard errors.
    """
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return "unknown", None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("invalid number") from None
    if not number.is_finite() or number < 0:
        raise ValueError("invalid number")
    return "value", number


def quote(usage: dict, rates: dict) -> Decimal | None:
    """Price one flat-rate call in yuan, or None when it cannot be priced offline.

    ``input_tokens`` already includes ``cache_read_tokens``. The cached portion
    is billed exactly once at the cached rate and the remainder at the input
    rate, so a cache hit is never charged twice.

    Missing measurements/rates or any extra billing dimension (cache writes,
    tiers, ...) yield None. Negative, non-finite, or unparseable numbers and
    cache_read_tokens > input_tokens raise ValueError.
    """
    if not isinstance(usage, dict) or not isinstance(rates, dict):
        return None
    # The only supported schema is the flat three-item example. Anything else
    # is an unknown billing dimension rather than a price we could guess.
    if set(usage) != set(USAGE_KEYS) or set(rates) != set(RATE_KEYS):
        return None

    tokens, prices = {}, {}
    for key in USAGE_KEYS:
        kind, number = _scalar(usage[key])
        if kind == "unknown":
            return None
        tokens[key] = number
    for key in RATE_KEYS:
        kind, number = _scalar(rates[key])
        if kind == "unknown":
            return None
        prices[key] = number

    if tokens["cache_read_tokens"] > tokens["input_tokens"]:
        raise ValueError("cache_read_tokens exceeds input_tokens")

    fresh = tokens["input_tokens"] - tokens["cache_read_tokens"]
    with localcontext() as ctx:
        ctx.prec = 96
        return (fresh * prices["input"]
                + tokens["cache_read_tokens"] * prices["cached"]
                + tokens["output_tokens"] * prices["output"]) / _MILLION
