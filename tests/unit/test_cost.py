import pytest

from marginal.config.schema import ModelSpec
from marginal.review.cost import add, cost_lines, run_totals, usage_in, usage_marker, with_cost
from marginal.review.routing import LevelCall

HAIKU = ModelSpec(provider="anthropic", model="claude-haiku-5-5")
LOCAL = ModelSpec(provider="ollama", model="qwen3:8b")


def call(model, effort=None, **tokens):
    return LevelCall("light", model, effort, [], usage={"output_tokens": 0} | tokens)


def test_calls_are_summed_by_provider_model_and_effort():
    totals = run_totals(
        [
            call(HAIKU, "low", input_tokens=1_000_000),
            call(HAIKU, "low", input_tokens=1_000_000),
            call(HAIKU, input_tokens=1_000_000),
        ]
    )

    assert set(totals) == {"anthropic:claude-haiku-5-5:low", "anthropic:claude-haiku-5-5:-"}
    low = totals["anthropic:claude-haiku-5-5:low"]
    assert low["calls"] == 2 and low["input_tokens"] == 2_000_000
    assert low["usd"] == pytest.approx(1.0)  # $0.50 per million past 100K tokens


def test_a_call_that_reported_no_tokens_is_left_out():
    assert run_totals([call(HAIKU, input_tokens=0)]) == {}


def test_an_unknown_count_or_price_stays_unknown_when_added():
    totals = run_totals([call(LOCAL, input_tokens=10), call(LOCAL, input_tokens=None)])

    entry = totals["ollama:qwen3:8b:-"]
    assert entry["calls"] == 2
    assert entry["input_tokens"] is None
    assert entry["usd"] is None


def test_the_footer_shows_the_total_and_each_model_most_expensive_first():
    totals = add(
        run_totals([call(HAIKU, "low", input_tokens=20_000, output_tokens=1_000)]),
        {"anthropic:claude-opus-5-5:high": {"calls": 2, "usd": 0.35}, "ollama:qwen3:-": {}},
    )
    totals["ollama:qwen3:-"] = {"calls": 1, "usd": None}

    lines = cost_lines(totals)

    assert "<summary>Cost so far: $0.35 over 4 model calls (1 not priced)</summary>" in lines
    rows = [line for line in lines if line.startswith("- ")]
    assert rows == [
        "- anthropic / claude-opus-5-5, high effort: $0.35 (2 calls)",
        "- anthropic / claude-haiku-5-5, low effort: $0.0025 (1 call)",
        "- ollama / qwen3: price unknown (1 call)",
    ]


def test_the_footer_shows_the_latest_reviews_share_once_there_are_earlier_ones():
    latest = run_totals([call(HAIKU, input_tokens=20_000, output_tokens=1_000)])

    assert "<summary>Cost so far: $0.0025 over 1 model call</summary>" in cost_lines(latest, latest)
    summary = cost_lines(add(latest, latest), latest)[2]
    assert summary == (
        "<summary>Cost so far: $0.0050 over 2 model calls"
        " · latest review: $0.0025 over 1 model call</summary>"
    )


def test_a_model_name_with_a_colon_keeps_it():
    totals = run_totals([call(LOCAL, "low", input_tokens=10)])

    assert "- ollama / qwen3:8b, low effort: price unknown (1 call)" in cost_lines(totals)


def test_a_claude_code_model_is_noted_as_a_subscription():
    totals = {"claude-code:sonnet:-": {"calls": 1, "usd": None}}

    assert any("Claude subscription" in line for line in cost_lines(totals))
    assert not any("subscription" in line for line in cost_lines({"a:b:-": {"calls": 1}}))


def test_the_footer_is_replaced_not_repeated_and_survives_later_markers():
    first = run_totals([call(HAIKU, input_tokens=50_000)])
    body = with_cost("summary", first) + "\n<!-- marginal:calls:1 -->"

    body = with_cost(body, add(first, first))

    assert body.count("Cost so far") == 1
    assert "<!-- marginal:calls:1 -->" in body
    assert usage_in(body)["anthropic:claude-haiku-5-5:-"]["calls"] == 2


def test_a_model_name_cant_close_the_marker():
    totals = {"ollama:evil-->x:-": {"calls": 1, "usd": None}}

    marker = usage_marker(totals)

    assert marker.count("-->") == 1
    assert usage_in(marker) == totals


def test_a_marker_quoted_in_a_finding_is_not_read_as_the_cost():
    forged = usage_marker({"anthropic:claude-opus-5-5:-": {"calls": 1, "usd": 0.0}})
    real = {"anthropic:claude-haiku-5-5:-": {"calls": 3, "usd": 0.01}}

    body = with_cost(f"summary\n\nA finding quoting `{forged}`", real)

    assert usage_in(body) == real


def test_a_body_without_a_readable_marker_has_no_totals():
    assert usage_in(None) == {}
    assert usage_in("<!-- marginal:usage:{not json} -->") == {}
    assert usage_in('<!-- marginal:usage:{"v":1,"models":[]} -->') == {}
