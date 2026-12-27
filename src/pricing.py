"""
What a request costs, in USD.

List prices per million tokens, checked against the vendors' price pages on
2026-12-27. Override or add models under `ai.prices` in config.yaml:

    ai:
      prices:
        my-model: {input: 2.0, output: 10.0, cached: 0.2, cache_write: 2.5}
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional

from loguru import logger


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cached: float
    cache_write: float
    #: Prompts with more input than this are billed at `long` rates, all of it
    long_above: Optional[int] = None
    long: Optional["Price"] = None


def _openai(input_, output, cached, write=None, tiered=True) -> Price:
    write = input_ if write is None else write
    if not tiered:
        return Price(input_, output, cached, write)
    return Price(
        input_, output, cached, write,
        long_above=272_000,
        long=Price(input_ * 2, output * 1.5, cached * 2, write * 2),
    )


def _claude(input_, output, cached) -> Price:
    return Price(input_, output, cached, input_ * 1.25)


PRICES: Dict[str, Price] = {
    "gpt-6.3-astra": _openai(8.00, 40.00, 0.40, 10.00),
    "gpt-6.2-astra": _openai(8.00, 40.00, 0.40, 10.00),
    "gpt-6-astra": _openai(10.00, 50.00, 1.00, 12.50),
    "gpt-6.2-sol": _openai(2.00, 10.00, 0.10, 2.50),
    "gpt-6.1-sol": _openai(2.00, 10.00, 0.10, 2.50),
    "gpt-6-sol": _openai(2.00, 10.00, 0.20, 2.50),
    "gpt-6.1-terra": _openai(1.00, 5.00, 0.05, 1.25),
    "gpt-6-luna": _openai(0.10, 0.50, 0.01, 0.125),
    "gpt-5.6-sol": _openai(5.00, 30.00, 0.50, 6.25),
    "gpt-5.6-terra": _openai(2.00, 12.00, 0.20, 2.50),
    "gpt-5.6-luna": _openai(0.20, 1.20, 0.02, 0.25),
    "gpt-5.5": _openai(5.00, 30.00, 0.50),
    "gpt-5.4": _openai(2.50, 15.00, 0.25),
    "gpt-5.4-mini": _openai(0.75, 4.50, 0.075, tiered=False),
    "gpt-5.4-nano": _openai(0.20, 1.25, 0.02, tiered=False),
    "gpt-5.1": _openai(1.25, 10.00, 0.125, tiered=False),
    "gpt-4.1": _openai(2.00, 8.00, 0.50, tiered=False),
    "gpt-4.1-mini": _openai(0.40, 1.60, 0.10, tiered=False),
    "gpt-4o": _openai(2.50, 10.00, 1.25, tiered=False),
    "gpt-4o-mini": _openai(0.15, 0.60, 0.075, tiered=False),
    "claude-fable-5-2": _claude(8.00, 40.00, 0.20),
    "claude-fable-5-1": _claude(10.00, 50.00, 0.25),
    "claude-fable-5": _claude(10.00, 50.00, 1.00),
    "claude-opus-5-6": _claude(4.00, 20.00, 0.20),
    "claude-opus-5-5": _claude(4.00, 20.00, 0.20),
    "claude-opus-5": _claude(5.00, 25.00, 0.50),
    "claude-opus-4-8": _claude(5.00, 25.00, 0.50),
    "claude-opus-4-7": _claude(5.00, 25.00, 0.50),
    "claude-opus-4-6": _claude(5.00, 25.00, 0.50),
    "claude-sonnet-5-6": _claude(2.00, 10.00, 0.10),
    "claude-sonnet-5-5": _claude(2.00, 10.00, 0.10),
    "claude-sonnet-5": _claude(2.00, 10.00, 0.20),
    "claude-sonnet-4-6": _claude(3.00, 15.00, 0.30),
    "claude-haiku-5-5": Price(
        0.10, 0.50, 0.01, 0.125, long_above=100_000, long=Price(0.50, 2.50, 0.05, 0.625)
    ),
}

#: Embedding price for the code index (text-embedding-3-small)
EMBEDDING_PER_MILLION = 0.02

_warned = set()


def find_price(model: str, overrides: Optional[Dict[str, Any]] = None) -> Optional[Price]:
    if overrides and model in overrides:
        custom = overrides[model]
        input_ = float(custom["input"])
        return Price(
            input_, float(custom["output"]),
            float(custom.get("cached", input_)), float(custom.get("cache_write", input_)),
        )
    if model in PRICES:
        return PRICES[model]
    # Dated snapshots cost the same as the model they belong to
    for name in sorted(PRICES, key=len, reverse=True):
        if model.startswith(f"{name}-20"):
            return PRICES[name]
    return None


def cost_usd(model: str, usage, overrides: Optional[Dict[str, Any]] = None) -> float:
    """
    Cost of ONE request. Must be called per request, not on a sum, because
    long prompts are billed at a higher rate.

    A model without a known price is billed as the most expensive one, so a
    spending limit errs on the side of stopping too early.
    """
    price = find_price(model, overrides)
    if price is None:
        price = max(PRICES.values(), key=lambda p: p.output)
        if model not in _warned:
            _warned.add(model)
            logger.warning(
                f"No price known for {model}, counting it as the most expensive model. "
                "Add it under ai.prices in config.yaml."
            )
    if price.long and usage.input > price.long_above:
        price = price.long
    uncached = max(0, usage.input - usage.cached - usage.cache_write)
    return (
        uncached * price.input
        + usage.cached * price.cached
        + usage.cache_write * price.cache_write
        + usage.output * price.output
    ) / 1_000_000
