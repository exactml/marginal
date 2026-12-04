"""What a model call costs: from Pydantic's genai-prices data, or from a
price the team sets on the model in `models.<role>.price`. A model Ollama
serves costs $0 unless the team sets a price.

genai-prices bundles its price data in the package, and marginal never asks
it to download newer data, so a review makes no network call for prices and
the same version always prices a call the same way. New prices arrive with a
new genai-prices version.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import version

from genai_prices import Usage, calc_price

from marginal.config.schema import ModelPriceOverride, ModelSpec
from marginal.providers.base import USAGE_KEYS

PRICES_VERSION = version("genai-prices")

# Providers whose models genai-prices lists, so an unknown model ID there is
# most often a typo. `claude-code` uses short aliases, and Ollama serves
# whatever the team pulls.
LISTED_PROVIDERS = ("anthropic", "openai")


# A model Ollama serves runs on the team's own hardware, with no per-token bill.
_SELF_HOSTED = ModelPriceOverride(input=0, output=0)


def _override(spec: ModelSpec) -> ModelPriceOverride | None:
    """The price `spec` sets, else $0 for a model Ollama serves."""
    if spec.price is None and spec.provider == "ollama":
        return _SELF_HOSTED
    return spec.price


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens at the short-prompt rate, enough to compare models."""

    input: float
    output: float


def price_for(spec: ModelSpec) -> ModelPrice | None:
    """`spec`'s price, or None when neither the config nor genai-prices has one."""
    override = _override(spec)
    if override is not None:
        return ModelPrice(override.input, override.output)
    try:
        listed = calc_price(
            Usage(input_tokens=0), model_ref=spec.model, provider_id=spec.provider
        ).model_price
    except LookupError:
        return None
    return ModelPrice(_base(listed.input_mtok), _base(listed.output_mtok))


def call_cost(spec: ModelSpec, tokens: dict[str, int | None]) -> float | None:
    """USD for `tokens` (keyed as `marginal.providers.base.USAGE_KEYS`) on
    `spec`, or None when a token count or the price is unknown: a missing
    price is never guessed. Long prompts are priced at their own rate."""
    if tokens.get("input_tokens") is None or tokens.get("output_tokens") is None:
        return None
    counts = {key: tokens[key] for key in USAGE_KEYS if tokens.get(key)}
    price = _override(spec)
    if price is not None:
        read, write = counts.get("cache_read_tokens", 0), counts.get("cache_write_tokens", 0)
        uncached = counts.get("input_tokens", 0) - read - write
        return (
            uncached * price.input
            + read * (price.input if price.cache_read is None else price.cache_read)
            + write * (price.input if price.cache_write is None else price.cache_write)
            + counts.get("output_tokens", 0) * price.output
        ) / 1_000_000
    try:
        return float(
            calc_price(Usage(**counts), model_ref=spec.model, provider_id=spec.provider).total_price
        )
    except (LookupError, ValueError):
        # ValueError: counts genai-prices won't price, such as more cached
        # tokens than input. The review still runs; only its cost is unknown.
        return None


def _base(price: object) -> float:
    """The short-prompt rate of a price that may have long-prompt tiers."""
    if price is None:
        return 0.0
    return float(getattr(price, "base", price))
