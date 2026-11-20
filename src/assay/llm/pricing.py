"""Per-million-token prices in USD, used for cost logging (PLAN.md section 2, "Models")."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    # Long-context tier: prices that apply when one request's input exceeds `long_threshold`.
    long_threshold: int | None = None
    long_input: float | None = None
    long_output: float | None = None


CACHE_WRITE_MULTIPLIER = 1.25  # 5-minute cache writes

PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(
        0.10, 0.50, 0.01, long_threshold=100_000, long_input=0.50, long_output=2.50
    ),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.20),
    "claude-opus-5-5": Price(4.00, 20.00, 0.20),
    # Possible server-side fallback targets.
    "claude-sonnet-5": Price(2.00, 10.00, 0.20),
    "claude-opus-5": Price(5.00, 25.00, 0.50),
    "claude-opus-4-8": Price(5.00, 25.00, 0.50),
    "claude-opus-4-7": Price(5.00, 25.00, 0.50),
}
# Unknown models are costed at the most expensive current rate, so totals never under-report.
UNKNOWN_PRICE = Price(10.00, 50.00, 1.00)


def price_for(model: str) -> Price:
    return PRICES.get(model, UNKNOWN_PRICE)


def cost_usd(
    model: str, *, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int
) -> float:
    price = price_for(model)
    total_input = input_tokens + cache_read + cache_write
    in_rate, out_rate = price.input, price.output
    if price.long_threshold is not None and total_input > price.long_threshold:
        in_rate = price.long_input or in_rate
        out_rate = price.long_output or out_rate
    total = (
        input_tokens * in_rate
        + cache_write * in_rate * CACHE_WRITE_MULTIPLIER
        + cache_read * price.cache_read
        + output_tokens * out_rate
    )
    return total / 1_000_000
