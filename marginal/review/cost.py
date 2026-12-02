"""What a PR's reviews cost, by provider, model and effort.

Each run adds its model calls to the totals recorded, hidden, in marginal's
newest summary on the PR, and the summary shows them in a collapsed footer.
`marginal stats` reads the same marker. Tokens are kept, not just dollars, so
a cost can be worked out again; `usd` is what the calls cost at the price
marginal had when they ran, so a later price change doesn't rewrite a PR.
"""

from __future__ import annotations

import json
import re

from marginal.providers.base import USAGE_KEYS
from marginal.providers.pricing import PRICES_VERSION
from marginal.review.routing import LevelCall

Totals = dict[str, dict[str, float | int | None]]

_MARKER = re.compile(r"<!-- marginal:usage:(\{.*?\}) -->")
# The footer and the marker after it, so a later run can replace both.
_BLOCK = re.compile(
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


def cost_lines(totals: Totals, latest: Totals | None = None) -> list[str]:
    """The collapsed footer: the PR's total, the latest review's share when
    there were earlier ones, then a line per provider, model and effort."""
    if not totals:
        return []
    summary = f"Cost so far: {_spend(totals)}"
    if latest and _calls(latest) < _calls(totals):
        summary += f" · latest review: {_spend(latest)}"
    lines = ["", "<details>", f"<summary>{summary}</summary>", ""]
    for key, entry in sorted(totals.items(), key=lambda kv: -(kv[1].get("usd") or 0)):
        n = entry.get("calls") or 0
        price = "price unknown" if entry.get("usd") is None else money(entry["usd"])
        lines.append(f"- {label(key)}: {price} ({n} call{'s' if n != 1 else ''})")
    note = f"List prices from genai-prices {PRICES_VERSION}, or `models.<role>.price`."
    if any(key.startswith("claude-code:") for key in totals):
        note += " A `claude-code` model runs on a Claude subscription, not billed per token."
    lines += ["", note, "", "</details>"]
    return lines


def _calls(totals: Totals) -> int:
    return sum(e.get("calls") or 0 for e in totals.values())


def _spend(totals: Totals) -> str:
    usd, unpriced = total_usd(totals)
    calls = _calls(totals)
    text = f"{money(usd)} over {calls} model call{'s' if calls != 1 else ''}"
    return text + (f" ({unpriced} not priced)" if unpriced else "")


def usage_marker(totals: Totals) -> str:
    data = json.dumps({"v": _VERSION, "models": totals}, separators=(",", ":"))
    # `>` only occurs inside strings, where its escape reads back the same; it
    # keeps a model name from closing the HTML comment.
    data = data.replace(">", "\\u003e")
    return f"<!-- marginal:usage:{data} -->"


def with_cost(body: str, totals: Totals, latest: Totals | None = None) -> str:
    """`body` with its cost footer and marker replaced by `totals`', noting
    what the `latest` review's calls cost."""
    body = _BLOCK.sub("", body).rstrip()
    if not totals:
        return body
    return "\n".join([body, *cost_lines(totals, latest), usage_marker(totals)])


def label(key: str) -> str:
    """`provider / model, effort effort` from a `provider:model:effort` key.
    A model name can hold a colon (Ollama's `qwen3:8b`); a provider and an
    effort can't, so they're split off the two ends."""
    provider, _, rest = key.partition(":")
    model, _, effort = rest.rpartition(":")
    return f"{provider} / {model}" + ("" if effort == "-" else f", {effort} effort")


def money(usd: float) -> str:
    return f"${usd:,.2f}" if usd >= 0.1 else f"${usd:.4f}"
