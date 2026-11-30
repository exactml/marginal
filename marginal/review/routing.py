"""Route each changed file to a review level, with no model call (ADR 0014)."""

from __future__ import annotations

from dataclasses import dataclass, field

from marginal.config.schema import ModelSpec, ReviewLevels
from marginal.graph import ChangedDefinition, SymbolGraph
from marginal.review.render import is_ignored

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

    `graph` is the code graph (None when it's off or failed to build) and
    `changed` the definitions the diff touches, with their out-of-diff
    callers. A file the graph didn't see is never `light`, and files linked
    by a call share the higher of their levels.
    """
    names = [str(f["filename"]) for f in files]
    defined = {d.definition.file for d in changed}
    called_from_outside = {d.definition.file for d in changed if d.callers}
    routes = {
        str(f["filename"]): _route(f, levels, graph, defined, called_from_outside) for f in files
    }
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


def _route(
    file: dict[str, object],
    levels: ReviewLevels,
    graph: SymbolGraph | None,
    defined: set[str],
    called_from_outside: set[str],
) -> Route:
    name = str(file["filename"])
    deep, light = levels.deep, levels.light
    if deep is not None:
        if is_ignored(name, deep.paths):
            return Route(name, DEEP, "matches review.levels.deep.paths")
        if name in called_from_outside:
            return Route(name, DEEP, "changes a definition with callers outside the diff")
    if light is not None and is_ignored(name, light.paths):
        lines = _changed_lines(file.get("patch"))
        if lines is None:
            return Route(name, STANDARD, "no diff to count its lines")
        if lines > light.max_lines:
            return Route(name, STANDARD, f"{lines} changed lines, over light.max_lines")
        if name in defined:
            return Route(name, STANDARD, "changes a definition")
        if name.endswith(".py") and not _graph_saw(name, file, graph):
            return Route(name, STANDARD, "the code graph couldn't read it")
        return Route(name, LIGHT, f"matches review.levels.light.paths, {lines} lines")
    return Route(name, STANDARD, "no level rule matched")


def _graph_saw(name: str, file: dict[str, object], graph: SymbolGraph | None) -> bool:
    """Whether the graph parsed this Python file, so "no definition changed" is
    something it saw: never for a deleted file, whose definitions are gone."""
    return (
        graph is not None and name not in graph.unparsed_files and file.get("status") != "removed"
    )


def _changed_lines(patch: object) -> int | None:
    if not patch:
        return None
    lines = str(patch).splitlines()
    # Only hunk lines count: a removed `---` line is a change, not a file header.
    start = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
    return sum(1 for line in lines[start:] if line[:1] in "+-")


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

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level,
            "provider": self.model.provider,
            "model": self.model.model,
            "effort": self.effort,
            "files": [str(f["filename"]) for f in self.files],
            "input_tokens": (self.usage or {}).get("input_tokens"),
            "output_tokens": (self.usage or {}).get("output_tokens"),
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


def level_lines(calls: list[LevelCall]) -> list[str]:
    """The summary lines naming which model and effort reviewed which files,
    and any level whose model failed."""
    ran = [c for c in calls if c.error is None]
    lines = [
        "",
        "Review levels: "
        + " · ".join(
            f"{c.level}: {c.model.provider} / {c.model.model}"
            + (f", {c.effort} effort" if c.effort else "")
            + f" ({len(c.files)} file{'s' if len(c.files) != 1 else ''})"
            for c in ran
        ),
    ]
    for c in calls:
        if c.error is not None:
            lines.append(
                f"⚠️ review.levels.{c.level} ({c.model.provider} / {c.model.model}) failed, so "
                f"its {len(c.files)} file(s) were reviewed by models.reviewer: {c.error}"
            )
    return lines
