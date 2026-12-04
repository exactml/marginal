import pytest

from marginal.config.schema import ModelPriceOverride, ModelSpec
from marginal.providers.pricing import ModelPrice, call_cost, price_for


def spec(provider: str, model: str, price: ModelPriceOverride | None = None) -> ModelSpec:
    return ModelSpec(provider=provider, model=model, price=price)


def tokens(**counts: int | None) -> dict[str, int | None]:
    return {"input_tokens": 0, "output_tokens": 0} | counts


def test_price_for_reads_list_prices():
    assert price_for(spec("anthropic", "claude-opus-5-5")) == ModelPrice(4.0, 20.0)
    # A model with long-prompt tiers is compared at its short-prompt rate.
    assert price_for(spec("anthropic", "claude-haiku-5-5")) == ModelPrice(0.1, 0.5)


def test_unlisted_models_have_no_price():
    assert price_for(spec("anthropic", "claude-unknown")) is None
    assert call_cost(spec("anthropic", "claude-unknown"), tokens(output_tokens=10)) is None


def test_an_ollama_model_costs_nothing_unless_priced():
    assert price_for(spec("ollama", "llama3")) == ModelPrice(0, 0)
    assert call_cost(spec("ollama", "llama3"), tokens(output_tokens=100_000)) == 0.0
    # Unknown token counts stay unknown, never $0.
    assert call_cost(spec("ollama", "llama3"), {"input_tokens": None, "output_tokens": 5}) is None


def test_each_kind_of_token_is_priced_at_its_own_rate():
    # Haiku 5.5: $0.10 in, $0.50 out, $0.01 cache read, $0.20 a 1h cache write.
    cost = call_cost(
        spec("anthropic", "claude-haiku-5-5"),
        tokens(
            input_tokens=35_000,
            cache_read_tokens=20_000,
            cache_write_tokens=3_000,
            cache_write_1h_tokens=3_000,
            output_tokens=2_500,
        ),
    )
    # 12K uncached $0.0012 + 3K written $0.0006 + 20K read $0.0002 + out $0.00125
    assert cost == pytest.approx(0.00325)


def test_a_long_prompt_is_priced_at_its_tier():
    short = call_cost(spec("anthropic", "claude-haiku-5-5"), tokens(input_tokens=50_000))
    long = call_cost(spec("anthropic", "claude-haiku-5-5"), tokens(input_tokens=150_000))
    assert long > 3 * short


def test_an_unknown_count_has_no_cost():
    assert call_cost(spec("anthropic", "claude-opus-5-5"), tokens(input_tokens=None)) is None


def test_a_price_in_config_wins_and_charges_cache_at_input_by_default():
    override = ModelPriceOverride(input=2.0, output=10.0, cache_read=0.2)
    custom = spec("anthropic", "claude-opus-5-5", override)
    assert price_for(custom) == ModelPrice(2.0, 10.0)
    cost = call_cost(
        custom,
        tokens(
            input_tokens=1_000_000,
            cache_read_tokens=500_000,
            cache_write_tokens=100_000,
            output_tokens=100_000,
        ),
    )
    # 400K uncached $0.80 + 500K read $0.10 + 100K written at input $0.20 + out $1.00
    assert cost == pytest.approx(2.10)
    # A model genai-prices doesn't list gets a cost from its config price.
    assert call_cost(spec("ollama", "qwen3", override), tokens(output_tokens=100_000)) == 1.0
