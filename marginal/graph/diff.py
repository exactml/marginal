"""Map a diff's changed definitions to their out-of-diff callers."""

from __future__ import annotations

import re
from collections import defaultdict

from pydantic import BaseModel, ConfigDict, Field

from marginal.graph.schema import CallSite, Definition, SymbolGraph

__all__ = ["ChangedDefinition", "find_out_of_diff_callers"]

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


class ChangedDefinition(BaseModel):
    """A `Definition` whose line span overlaps one of a diff's hunks.

    `callers` only ever holds call sites outside the diff's own changed
    files -- a caller already visible in the diff gives a reviewer nothing
    the diff doesn't already show it directly, so it's dropped rather than
    repeated.
    """

    model_config = ConfigDict(extra="forbid")

    definition: Definition
    callers: list[CallSite] = Field(default_factory=list)


def find_out_of_diff_callers(
    graph: SymbolGraph, files: list[dict[str, object]]
) -> list[ChangedDefinition]:
    """Every `graph` definition a PR's diff changes, with its out-of-diff callers.

    `files` is the same GitHub "pull request files" shape `marginal.cli.review`
    already works with: each entry's `filename` and `patch` (a unified diff,
    absent or empty for a binary/oversized file GitHub didn't send one for --
    that file simply contributes no hunks, and so no changed definitions). A
    definition counts as changed if its `line_start`..`line_end` span holds an
    added line or the spot a line was removed from. The context lines around
    an edit don't count, so a definition that only sits next to one is
    skipped. A definition changed in more than one place is reported once.

    A caller counts as out of the diff unless its line is inside one of the
    diff's hunks, the part the model already sees -- a caller elsewhere in a
    changed file is exactly as hidden as one in another file. Callers in the
    definition's own file come first.
    """
    hunks = {str(file["filename"]): _hunk_ranges(str(file.get("patch", ""))) for file in files}
    definitions_by_file: dict[str, list[Definition]] = defaultdict(list)
    for definition in graph.definitions.values():
        definitions_by_file[definition.file].append(definition)

    changed: dict[str, ChangedDefinition] = {}
    for file in files:
        filename = str(file["filename"])
        patch = str(file.get("patch", ""))
        candidates = definitions_by_file.get(filename, [])
        for start, end in _changed_ranges(patch):
            for definition in candidates:
                if definition.qualified_name in changed:
                    continue
                if definition.line_end < start or definition.line_start > end:
                    continue
                callers = sorted(
                    (
                        site
                        for site in graph.callers.get(definition.qualified_name, [])
                        if not _in_hunks(site, hunks)
                    ),
                    key=lambda site: site.file != definition.file,
                )
                changed[definition.qualified_name] = ChangedDefinition(
                    definition=definition, callers=callers
                )

    return list(changed.values())


def _in_hunks(site: CallSite, hunks: dict[str, list[tuple[int, int]]]) -> bool:
    return any(start <= site.line <= end for start, end in hunks.get(site.file, []))


def _changed_ranges(patch: str) -> list[tuple[int, int]]:
    """The new-file `(start, end)` line ranges `patch` adds or removes lines at.

    Removed lines that added lines replace are marked by those. Removed lines
    with no added ones after them have no new-file line, so they mark the
    lines on both sides of where they were.
    """
    ranges: list[tuple[int, int]] = []
    line = 0
    removed = False  # removed lines not yet replaced by added ones
    for text in [*patch.splitlines(), None]:
        is_removal_end = text is None or not text.startswith(("-", "+", "\\"))
        if removed and is_removal_end:
            ranges.append((max(line - 1, 1), line))
            removed = False
        if text is None:
            break
        if match := _HUNK_HEADER.match(text):
            line = int(match.group(1))
        elif not line:
            continue  # file headers before the first hunk, or a deleted file
        elif text.startswith("-"):
            removed = True
        elif text.startswith("+"):
            ranges.append((line, line))
            line += 1
            removed = False
        elif not text.startswith("\\"):
            line += 1
    return ranges


def _hunk_ranges(patch: str) -> list[tuple[int, int]]:
    """The new-file `(start, end)` inclusive line range of every hunk in `patch`."""
    ranges = []
    for line in patch.splitlines():
        match = _HUNK_HEADER.match(line)
        if not match:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        ranges.append((start, start + max(count, 1) - 1))
    return ranges
