"""What a PR's reviews cost, by provider, model and effort.

Each summary ends with one collapsed footer: what its own review cost, by
model with tokens, and what the PR's reviews have cost so far. Hidden with them: a
record per review round (its date, its calls by model) and the PR's totals,
which each run adds to. A push that posts nothing records its round in the
newest summary, and so does a `marginal compact` re-check. `marginal stats`
reads the same markers. Tokens are kept, not just dollars, so a cost can be
worked out again; `usd` is what the calls cost at the price marginal had
when they ran, so a later price change doesn't rewrite a PR.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from marginal.providers.base import USAGE_KEYS
from marginal.providers.pricing import PRICES_VERSION
from marginal.review.routing import LevelCall

Totals = dict[str, dict[str, float | int | None]]

Run = dict[str, object]

_MARKER = re.compile(r"<!-- marginal:usage:(\{.*?\}) -->")
_RUN = re.compile(r"<!-- marginal:run:(\{.*?\}) -->")
# Around the cost block, so a later push can rebuild it whole.
_START = "<!-- marginal:cost -->"
_END = "<!-- /marginal:cost -->"
# The footer #328 wrote, before the block had start and end markers.
_UNMARKED = re.compile(
    r"\n*<details>\n<summary>Cost so far: .*?</details>\n<!-- marginal:usage:\{.*?\} -->",
    re.DOTALL,
)
_VERSION = 1


def _key(call: LevelCall) -> str:
    return f"{call.model.provider}:{call.model.model}:{call.effort or '-'}"


def run_totals(calls: list[LevelCall]) -> Totals:
    """The model calls one run made, summed by provider, model and effort.
    A call that reported no tokens at all, such as one that failed before
    the model ran, wasn't billed and is left out."""
    totals: Totals = {}
    for call in calls:
        if call.usage is None or (
            call.usage.get("input_tokens") == 0 and call.usage.get("output_tokens") == 0
        ):
            continue
        entry = {"calls": 1, **{k: call.usage.get(k) for k in USAGE_KEYS}, "usd": call.cost()}
        totals = add(totals, {_key(call): entry})
    return totals


def add(a: Totals, b: Totals) -> Totals:
    """`a` and `b` summed key by key. A count either side doesn't know stays
    unknown, since a partial sum would understate the cost."""
    out = {key: dict(entry) for key, entry in a.items()}
    for key, entry in b.items():
        if key not in out:
            out[key] = dict(entry)
            continue
        mine = out[key]
        for field in ("calls", *USAGE_KEYS, "usd"):
            x, y = mine.get(field), entry.get(field)
            mine[field] = None if x is None or y is None else x + y
    return out


def usage_in(body: str | None) -> Totals:
    """The totals a summary body records, or {} when it has none or they don't parse.
    The last marker is marginal's: `with_cost` puts it after the findings, and
    a finding in the body can quote code that holds a marker."""
    matches = _MARKER.findall(body or "")
    if not matches:
        return {}
    try:
        data = json.loads(matches[-1])
    except json.JSONDecodeError:
        return {}
    models = data.get("models") if isinstance(data, dict) else None
    return models if isinstance(models, dict) else {}


def total_usd(totals: Totals) -> tuple[float, int]:
    """The dollars the priced calls cost, and how many calls have no price."""
    usd = sum((e["usd"] for e in totals.values() if e.get("usd") is not None), 0.0)
    unpriced = sum(e.get("calls") or 0 for e in totals.values() if e.get("usd") is None)
    return usd, unpriced


def cost_lines(totals: Totals, runs: list[Run] | None = None) -> list[str]:
    """One collapsed footer: what this summary's own review cost, with each
    model's tokens, the pushes after it that posted nothing (they have no
    summary of their own), the `marginal compact` re-checks after it, then
    the PR's total by provider, model and effort."""
    if not totals:
        return []
    runs = runs or []
    own = runs[:1] if runs and runs[0].get("posted") else []
    later = [run for run in runs[len(own) :] if run.get("kind") != "compact"]
    rechecks = [run for run in runs[len(own) :] if run.get("kind") == "compact"]
    titles = [f"This review: {_spend(own[0]['models'])}"] if own else []
    titles.append(f"Cost so far: {_spend(totals)}")
    lines = ["", "<details>", f"<summary>{' · '.join(titles)}</summary>", ""]
    if own:
        lines += ["**This review**", *_token_rows(own[0]["models"]), ""]
    if later:
        lines += [_later(later), ""]
    if rechecks:
        noun = "re-check" if len(rechecks) == 1 else "re-checks"
        lines += [
            f"{len(rechecks)} later {noun} (marginal compact): {_spend(_summed(rechecks))}",
            "",
        ]
    lines.append("**Cost so far**")
    for key, entry in _by_cost(totals):
        lines.append(f"- {label(key)}: {_price(entry)} ({_n_calls(entry.get('calls') or 0)})")
    note = f"List prices from genai-prices {PRICES_VERSION}, or `models.<role>.price`."
    if any(key.startswith("claude-code:") for key in totals):
        note += " A `claude-code` model runs on a Claude subscription, not billed per token."
    return [*lines, "", note, "", "</details>"]


def _token_rows(models: Totals) -> list[str]:
    rows = []
    for key, entry in _by_cost(models):
        tokens = (
            f"{_count(entry.get('input_tokens'))} in · {_count(entry.get('output_tokens'))} out"
        )
        calls = _n_calls(entry.get("calls") or 0)
        rows.append(f"- {label(key)}: {tokens} · {_price(entry)} ({calls})")
    return rows


def new_run(review: int, models: Totals, *, posted: bool) -> Run:
    """One review round's record: its number on the PR, its date (UTC, no
    time), whether it posted a summary, and its calls by model."""
    date = datetime.now(UTC).date().isoformat()
    return {"v": _VERSION, "review": review, "date": date, "posted": posted, "models": models}


def runs_in(body: str | None) -> list[Run]:
    """The review rounds a summary body records, oldest first: its own,
    then the pushes after it that posted nothing. Only the cost block's are
    read, so a marker quoted in a finding isn't."""
    body = body or ""
    block = _block(body)
    runs = []
    for raw in _RUN.findall(body[slice(*block)]) if block else []:
        try:
            run = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(run, dict) and isinstance(run.get("models"), dict):
            runs.append(run)
    return runs


def _block(body: str) -> tuple[int, int] | None:
    """Where the last complete cost block starts and ends, if the body has one."""
    end = body.rfind(_END)
    start = body.rfind(_START, 0, end) if end != -1 else -1
    return None if start == -1 else (start, end + len(_END))


def _summed(runs: list[Run]) -> Totals:
    totals: Totals = {}
    for run in runs:
        totals = add(totals, run["models"])
    return totals


def _later(runs: list[Run]) -> str:
    push = "push" if len(runs) == 1 else "pushes"
    return f"{len(runs)} later {push} with nothing new: {_spend(_summed(runs))}"


def _by_cost(totals: Totals) -> list[tuple[str, dict]]:
    return sorted(totals.items(), key=lambda kv: -(kv[1].get("usd") or 0))


def _price(entry: dict) -> str:
    return "price unknown" if entry.get("usd") is None else money(entry["usd"])


def _count(tokens: object) -> str:
    return "?" if tokens is None else f"{tokens:,}"


def _n_calls(n: int) -> str:
    return f"{n} call{'s' if n != 1 else ''}"


def _spend(totals: Totals) -> str:
    usd, unpriced = total_usd(totals)
    calls = sum(e.get("calls") or 0 for e in totals.values())
    text = f"{money(usd)} over {calls} model call{'s' if calls != 1 else ''}"
    return text + (f" ({unpriced} not priced)" if unpriced else "")


def _marker(name: str, data: object) -> str:
    text = json.dumps(data, separators=(",", ":"))
    # `>` only occurs inside strings, where its escape reads back the same; it
    # keeps a model name from closing the HTML comment.
    return f"<!-- marginal:{name}:{text.replace('>', chr(92) + 'u003e')} -->"


def usage_marker(totals: Totals) -> str:
    return _marker("usage", {"v": _VERSION, "models": totals})


def cost_block(totals: Totals, runs: list[Run]) -> list[str]:
    """The lines a summary ends with: its review's cost, the PR's, and the
    hidden records `marginal stats` reads back."""
    if not totals:
        return []
    return [
        "",
        _START,
        *cost_lines(totals, runs),
        *(_marker("run", run) for run in runs),
        usage_marker(totals),
        _END,
    ]


def with_cost(body: str, totals: Totals, run: Run | None = None) -> str:
    """`body`, an earlier summary, with its cost block rebuilt from `totals`
    and its rounds plus `run`, a push that posted nothing."""
    runs = runs_in(body)
    if block := _block(body):
        # Markers written after the block (the review count) stay, before it.
        body = body[: block[0]].rstrip() + body[block[1] :]
    else:
        body = _UNMARKED.sub("", body)
    if run is not None:
        runs.append(run)
    return "\n".join([body.rstrip(), *cost_block(totals, runs)])


def label(key: str) -> str:
    """`provider / model, effort effort` from a `provider:model:effort` key.
    A model name can hold a colon (Ollama's `qwen3:8b`); a provider and an
    effort can't, so they're split off the two ends."""
    provider, _, rest = key.partition(":")
    model, _, effort = rest.rpartition(":")
    return f"{provider} / {model}" + ("" if effort == "-" else f", {effort} effort")


def money(usd: float) -> str:
    if usd == 0:
        return "$0"
    return f"${usd:,.2f}" if usd >= 0.1 else f"${usd:.4f}"
