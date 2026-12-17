"""Route each changed file to a review level, with no model call (ADR 0014)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from marginal.config.schema import LevelRule, ModelSpec, ReviewLevels
from marginal.graph import ChangedDefinition, SymbolGraph
from marginal.providers.base import USAGE_KEYS
from marginal.providers.pricing import call_cost
from marginal.review.render import NO_DIFF_REASON, alert, is_ignored

LIGHT, STANDARD, DEEP = "light", "standard", "deep"
_RANK = {LIGHT: 0, STANDARD: 1, DEEP: 2}


@dataclass(frozen=True)
class Route:
    filename: str
    level: str
    reason: str


def route_files(
    files: list[dict[str, object]],
    levels: ReviewLevels,
    graph: SymbolGraph | None,
    changed: list[ChangedDefinition],
) -> list[Route]:
    """Each of `files`' level and why, in `files`' order.

    `deep`'s rules are checked first, then `light`'s; a level applies when
    any of its rules matches, and a rule matches when all its conditions
    hold. Anything else is `standard`. Files linked by a call then share the
    higher of their levels. `graph` is the code graph (None when it's off or
    failed to build) and `changed` the definitions the diff touches, with
    their out-of-diff callers.
    """
    names = [str(f["filename"]) for f in files]
    called_from_outside = {d.definition.file for d in changed if d.callers}
    routes = {str(f["filename"]): _route(f, levels, called_from_outside) for f in files}
    links = _links(graph, changed, set(names))
    # Levels only go up, so this ends; repeating lets a chain a -> b -> c
    # all reach the highest level.
    moved = True
    while moved:
        moved = False
        for a, b in links:
            high, low = sorted((routes[a], routes[b]), key=lambda r: _RANK[r.level], reverse=True)
            if high.level != low.level:
                routes[low.filename] = Route(
                    low.filename, high.level, f"linked by a call to {high.filename}"
                )
                moved = True
    return [routes[name] for name in names]


def _route(file: dict[str, object], levels: ReviewLevels, called_from_outside: set[str]) -> Route:
    name = str(file["filename"])
    lines = _changed_lines(file.get("patch"))
    for level_name, level in ((DEEP, levels.deep), (LIGHT, levels.light)):
        if level is None:
            continue
        for index, rule in enumerate(level.rules):
            if _matches(rule, name, lines, name in called_from_outside):
                return Route(
                    name,
                    level_name,
                    f"review.levels.{level_name}.rules[{index}]: {_describe(rule)}",
                )
    return Route(name, STANDARD, "no level rule matched")


def _describe(rule: LevelRule) -> str:
    parts = []
    if rule.paths is not None:
        parts.append("paths " + ", ".join(rule.paths))
    if rule.max_changed_lines is not None:
        parts.append(f"at most {rule.max_changed_lines} changed lines")
    if rule.outside_callers:
        parts.append("callers outside the diff")
    return " and ".join(parts)


def _matches(rule: LevelRule, name: str, lines: int | None, called_from_outside: bool) -> bool:
    """Whether every condition `rule` sets holds. A file with no diff (binary,
    or too big for GitHub to send) has no line count, so `max_changed_lines`
    never holds for it."""
    if rule.paths is not None and not is_ignored(name, rule.paths):
        return False
    if rule.max_changed_lines is not None and (lines is None or lines > rule.max_changed_lines):
        return False
    return not (rule.outside_callers and not called_from_outside)


def _changed_lines(patch: object) -> int | None:
    if not patch:
        return None
    lines = str(patch).splitlines()
    # Only hunk lines count: a removed `---` line is a change, not a file header.
    start = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
    return sum(1 for line in lines[start:] if line.startswith(("+", "-")))


def _links(
    graph: SymbolGraph | None, changed: list[ChangedDefinition], names: set[str]
) -> set[tuple[str, str]]:
    """Pairs of changed files where one calls a definition the diff changes in the other."""
    if graph is None:
        return set()
    return {
        (site.file, d.definition.file)
        for d in changed
        for site in graph.callers.get(d.definition.qualified_name, [])
        if site.file in names and site.file != d.definition.file
    }


@dataclass
class LevelCall:
    """One model call of a review: a level's files, and once it ran, what it used."""

    level: str
    model: ModelSpec
    effort: str | None
    files: list[dict[str, object]]
    routes: list[Route] = field(default_factory=list)
    usage: dict[str, int | None] | None = None
    # Set on a level whose call failed; its files went to `models.reviewer`.
    error: str | None = None
    # The level whose files this call reviewed after that level's call failed.
    fallback_for: str | None = None

    def key(self) -> str:
        """`level:provider:model:effort`, `-` for no effort: what a finding
        it produced records about where it came from."""
        return f"{self.level}:{self.model.provider}:{self.model.model}:{self.effort or '-'}"

    def cost(self) -> float | None:
        """USD this call cost, None before it ran or when the price is unknown."""
        return None if self.usage is None else call_cost(self.model, self.usage)

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level,
            "provider": self.model.provider,
            "model": self.model.model,
            "effort": self.effort,
            "files": [str(f["filename"]) for f in self.files],
            **{key: (self.usage or {}).get(key) for key in USAGE_KEYS},
            "cost_usd": self.cost(),
            # Why each file got this level; empty when no levels are set.
            **({"why": {r.filename: r.reason for r in self.routes}} if self.routes else {}),
            **({"error": self.error} if self.error else {}),
            **({"fallback_for": self.fallback_for} if self.fallback_for else {}),
        }


def level_calls(
    files: list[dict[str, object]],
    levels: ReviewLevels,
    models: dict[str, ModelSpec],
    graph: SymbolGraph | None,
    changed: list[ChangedDefinition],
) -> list[LevelCall]:
    """One call per level that has files, deepest first, or a single
    `standard` call with every file when no level is set."""
    reviewer = models["reviewer"]
    if levels.light is None and levels.deep is None:
        return [LevelCall(STANDARD, reviewer, None, files)]
    routes = {r.filename: r for r in route_files(files, levels, graph, changed)}
    calls = []
    for level, setting in ((DEEP, levels.deep), (STANDARD, None), (LIGHT, levels.light)):
        group = [f for f in files if routes[str(f["filename"])].level == level]
        if not group:
            continue
        model = reviewer if setting is None else models[setting.model]
        effort = None if setting is None else setting.effort
        group_routes = [routes[str(f["filename"])] for f in group]
        calls.append(LevelCall(level, model, effort, group, group_routes))
    return calls


def seen_text(call: LevelCall, reviewed: int) -> str:
    """What one call of a split review read, for a finding it produced:
    its depth, the model that ran (a stand-in shows as itself) and its files."""
    depth = _DEPTH[call.fallback_for or call.level].replace("**", "")
    return f"{depth} · {call.model.model} · {len(call.files)} of {reviewed} files"


def coverage_lines(
    calls: list[LevelCall], skipped: list[tuple[str, str]], total: int, shown: int = 3
) -> list[str]:
    """A folded table of what the review read: one row per depth with its
    files and model, a stand-in noted on the row it stood in for, then one row
    per reason files were skipped. It opens by itself when something
    unexpected happened: a model failed, or GitHub sent no diff."""
    if not calls and not skipped:
        return []
    left_out = {name for name, _ in skipped}
    failed = {c.level: c for c in calls if c.error is not None}
    rows = []
    reviewed = 0
    for c in calls:
        if c.error is not None:
            continue
        names = [str(f["filename"]) for f in c.files if str(f["filename"]) not in left_out]
        if not names:
            continue
        reviewed += len(names)
        level = c.fallback_for or c.level
        how = c.model.model + (f" · {c.effort} effort" if c.effort else "")
        if c.fallback_for and c.fallback_for in failed:
            how = f"~~{failed[c.fallback_for].model.model}~~ → {c.model.model} · stand-in"
        rows.append(f"| {_DEPTH[level]} | {_file_list(names, shown)} | {how} |")
    reasons: dict[str, list[str]] = {}
    for name, reason in skipped:
        reasons.setdefault(reason, []).append(name)
    for reason, names in reasons.items():
        rows.append(f"| ⏭️ **Skipped** | {_file_list(names, shown)} | {reason} |")
    title = f"What marginal looked at · {reviewed} of {total} files"
    if skipped:
        title += f" · {len(skipped)} skipped"
    unexpected = bool(failed) or any(r == NO_DIFF_REASON for _, r in skipped)
    # A failed model's note goes above the table, with the summary's other notes.
    lines = []
    for level, c in failed.items():
        stand_in = next((s for s in calls if s.fallback_for == level), None)
        by = f"{stand_in.model.model} reviewed" if stand_in else "marginal skipped"
        lines += alert(
            "NOTE",
            f"{_DEPTH[level].split(' ', 1)[1].strip('*')}'s model failed",
            f"{c.model.model} failed ({plain_reason(c.error)}), so {by} those files instead.",
        )
    return [
        *lines,
        "",
        "<details open>" if unexpected else "<details>",
        f"<summary>{title}</summary>",
        "",
        "| | Files | How |",
        "|---|---|---|",
        *rows,
        "",
        "</details>",
    ]


# What a provider's error says, as one plain reason; the raw error stays in the CI log.
# A status code only as a whole word: "214291 tokens" isn't a 429.
_REASONS = [
    (r"credit balance is too low|insufficient_quota", "out of API credit"),
    (r"not_found|\b404\b", "no such model: check its name in `.marginal/config.yaml`"),
    (r"rate_limit|\b429\b", "rate limited"),
    (r"authentication|invalid x-api-key|\b401\b", "the API key was rejected"),
    (r"overloaded|\b529\b", "the provider is overloaded"),
    (r"no answer within", "no answer in time"),
]


def plain_reason(error: str) -> str:
    """One plain reason for a provider's `error`, or the error without its request id."""
    message = error.split(" (request_id")[0]
    for pattern, reason in _REASONS:
        if re.search(pattern, message, re.IGNORECASE):
            return reason
    return message


def _file_list(names: list[str], shown: int) -> str:
    """The first `shown` names, then how many more."""
    listed = " · ".join(f"`{n}`" for n in names[:shown])
    return listed + (f" and {len(names) - shown} more" if len(names) > shown else "")


# What each depth is called in the summary.
_DEPTH = {DEEP: "🔬 **Close look**", STANDARD: "🔍 **Standard**", LIGHT: "👀 **Quick look**"}
