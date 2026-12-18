"""Rough cost per run, from the usage the API reports.

Prices are US dollars per million tokens (Anthropic first-party API,
checked Dec 2026). Check the live pricing page before relying on these for
billing; the week 6 cost report should use real figures.
"""

from decimal import Decimal

# model: (input, output, cache read, cache write 5-min)
PRICES_PER_MTOK: dict[str, tuple[Decimal, Decimal, Decimal, Decimal]] = {
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10"), Decimal("0.10"), Decimal("2.50")),
    "claude-sonnet-5": (Decimal("2"), Decimal("10"), Decimal("0.20"), Decimal("2.50")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50"), Decimal("0.01"), Decimal("0.125")),
    "claude-opus-5-5": (Decimal("4"), Decimal("20"), Decimal("0.20"), Decimal("5")),
}

MILLION = Decimal(1_000_000)


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal | None:
    """Cost in USD, or None for a model not in the table."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    p_in, p_out, p_read, p_write = prices
    total = (
        input_tokens * p_in
        + output_tokens * p_out
        + cache_read_tokens * p_read
        + cache_write_tokens * p_write
    ) / MILLION
    return total.quantize(Decimal("0.000001"))
