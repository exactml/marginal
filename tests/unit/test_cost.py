import pytest

from marginal.config.schema import ModelSpec
from marginal.review.cost import (
    _marker,
    add,
    cost_block,
    cost_lines,
    new_run,
    run_totals,
    runs_in,
    usage_in,
    usage_marker,
    with_cost,
)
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


def test_the_cost_is_one_line_naming_models_without_a_price():
    totals = add(
        run_totals([call(HAIKU, "low", input_tokens=20_000, output_tokens=1_000)]),
        {"anthropic:claude-opus-5-5:high": {"calls": 2, "usd": 0.35}, "ollama:qwen3:-": {}},
    )
    totals["ollama:qwen3:-"] = {"calls": 1, "usd": None}

    assert cost_lines(totals) == [
        "",
        "💸 $0.35 for the whole PR · price unknown for ollama / qwen3: set `models.<role>.price`",
    ]


def test_a_summary_shows_its_own_push_and_the_whole_pr():
    own = new_run(
        2, run_totals([call(HAIKU, "low", input_tokens=20_000, output_tokens=1_000)]), posted=True
    )
    quiet = new_run(
        3, run_totals([call(HAIKU, "low", input_tokens=20_000, output_tokens=1_000)]), posted=False
    )

    totals = add(own["models"], quiet["models"])

    assert cost_lines(totals, [own, quiet]) == [
        "",
        "💸 **$0.0025** for this push · $0.0050 for the whole PR",
    ]
    # A summary from before rounds were recorded has no push of its own.
    assert cost_lines(totals, [quiet]) == ["", "💸 $0.0050 for the whole PR"]


def test_a_quiet_push_adds_its_round_and_keeps_the_summarys_own():
    first = run_totals([call(HAIKU, input_tokens=50_000)])
    own = new_run(1, first, posted=True)
    body = "\n".join(["summary", *cost_block(first, [own])]) + "\n<!-- marginal:calls:1 -->"

    body = with_cost(body, add(first, first), new_run(2, first, posted=False))

    assert body.count("💸") == 1 and "for this push" in body
    assert "<!-- marginal:calls:1 -->" in body
    assert [(r["review"], r["posted"]) for r in runs_in(body)] == [(1, True), (2, False)]
    assert usage_in(body)["anthropic:claude-haiku-5-5:-"]["calls"] == 2


def test_a_footer_written_before_the_block_markers_is_replaced():
    first = run_totals([call(HAIKU, input_tokens=50_000)])
    # The collapsed footer marginal wrote before the cost block had markers.
    old = "\n".join(
        [
            "summary",
            "",
            "<details>",
            "<summary>Cost so far: $0.05 over 1 model call</summary>",
            "",
            "- anthropic / claude-haiku-5-5: $0.05 (1 call)",
            "</details>",
            usage_marker(first),
            "<!-- marginal:calls:1 -->",
        ]
    )

    body = with_cost(old, add(first, first), new_run(2, first, posted=False))

    assert "Cost so far" not in body and body.count("💸") == 1
    assert body.count("marginal:usage") == 1
    assert "<!-- marginal:calls:1 -->" in body
    assert usage_in(body)["anthropic:claude-haiku-5-5:-"]["calls"] == 2


def test_a_run_marker_quoted_in_a_finding_is_not_a_round():
    forged = _marker("run", new_run(9, {}, posted=True))
    totals = run_totals([call(HAIKU, input_tokens=50_000)])

    body = "\n".join([f"summary quoting `{forged}`", *cost_block(totals, [])])

    assert runs_in(body) == []
    assert runs_in(f"summary quoting `{forged}`") == []


def test_a_model_name_with_a_colon_keeps_it():
    totals = {"ollama:qwen3:8b:low": {"calls": 1, "usd": None}}

    line = cost_lines(totals)[1]
    assert "price unknown for ollama / qwen3:8b, low effort" in line
    # Not also "no API cost": its price is unknown, not zero.
    assert "local model" not in line


def test_a_local_model_at_no_cost_says_so():
    totals = run_totals([call(LOCAL, "low", input_tokens=10)])

    assert cost_lines(totals) == ["", "💸 $0 for the whole PR · local model, no API cost"]
    # A team that priced its local model pays something: no note.
    priced = {"ollama:qwen3:-": {"calls": 1, "usd": 0.10}}
    assert cost_lines(priced) == ["", "💸 $0.10 for the whole PR"]


def test_a_claude_code_model_is_noted_as_a_subscription():
    totals = {"claude-code:sonnet:-": {"calls": 1, "usd": None}}

    assert any("Claude subscription" in line for line in cost_lines(totals))
    assert not any("price unknown" in line for line in cost_lines(totals))
    assert not any("subscription" in line for line in cost_lines({"a:b:-": {"calls": 1}}))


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


def test_marginal_compact_re_checks_count_toward_the_whole_pr():
    models = run_totals([call(HAIKU, "low", input_tokens=20_000, output_tokens=1_000)])
    own = new_run(2, models, posted=True)
    quiet = new_run(3, models, posted=False)
    recheck = new_run(3, models, posted=False) | {"kind": "compact"}

    lines = cost_lines(add(add(models, models), models), [own, quiet, recheck])

    assert lines == ["", "💸 **$0.0025** for this push · $0.0075 for the whole PR"]


def test_a_quiet_push_keeps_the_cost_line_above_the_footer():
    first = run_totals([call(HAIKU, input_tokens=50_000)])
    footer = "<sub>`d8bf6a1` · Reply to a finding to dispute it</sub>"
    body = "\n".join(["summary", *cost_block(first, [new_run(1, first, posted=True)]), "", footer])

    body = with_cost(body, add(first, first), new_run(2, first, posted=False))

    assert body.index("💸") < body.index(footer)
    assert body.rstrip().endswith(footer)


def test_a_model_with_no_price_is_never_shown_as_zero():
    totals = {"openai:new-model:-": {"calls": 1, "usd": None}}

    assert cost_lines(totals)[1].startswith("💸 price unknown for the whole PR")
