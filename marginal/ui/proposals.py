"""The open knowledge proposal, read live from GitHub for `marginal ui`.

The knowledge PR (branch `marginal/knowledge`) holds one YAML file per proposed
claim. Each is returned with its flags, the source lines it cites as they are
on the default branch now, and the accepted claim it replaces.
"""

from __future__ import annotations

from marginal.cli.propose import KNOWLEDGE_BRANCH
from marginal.context.knowledge import (
    KNOWLEDGE_DIR,
    REJECTED_DIR,
    REPO_DIR,
    AcceptedClaim,
    parse_accepted,
)
from marginal.github.client import GitHubClient
from marginal.ui.flags import LEVELS, as_dicts, flags_for, source_location, worst

# Lines shown on each side of the source line a claim cites.
_EVIDENCE_AROUND = 3


def is_claim_file(path: str) -> bool:
    return (
        path.startswith(f"{KNOWLEDGE_DIR}/")
        and not path.startswith(REJECTED_DIR)
        and path.endswith((".yaml", ".yml"))
    )


def load_proposals(client: GitHubClient) -> dict[str, object]:
    """The open knowledge PR's claims and the accepted ones on the default
    branch, each worst-flagged first, as JSON-ready data."""
    default = str(client.get_repository()["default_branch"])
    accepted = _read_claims(
        client, [f for f in client.list_files(KNOWLEDGE_DIR, default) if is_claim_file(f)], default
    )
    pull = next(
        (p for p in client.list_pull_requests(KNOWLEDGE_BRANCH) if p["state"] == "open"), None
    )
    status: dict[str, str] = {}
    proposed: list[tuple[str, str, AcceptedClaim]] = []
    if pull is not None:
        status = {
            str(f["filename"]): str(f["status"])
            for f in client.get_pull_request_files(int(pull["number"]))
            if is_claim_file(str(f["filename"]))
        }
        live = [p for p, change in status.items() if change != "removed"]
        proposed = _read_claims(client, live, str(pull["head"]["sha"]))

    accepted_claims = [c for _, _, c in accepted]
    claims = [c for _, _, c in proposed + accepted]
    sources = sorted({loc[0] for c in claims if (loc := source_location(c.source))})
    source_texts = client.get_files(sources, default) if sources else {}
    by_id = {c.id: c for c in accepted_claims}

    def row(path: str, text: str, claim: AcceptedClaim, against: list[AcceptedClaim]) -> dict:
        location = source_location(claim.source)
        source_text = source_texts.get(location[0]) if location else None
        flags = flags_for(claim, path, against, source_text)
        replaced = by_id.get(claim.supersedes or "")
        return {
            "path": path,
            "text": text,
            **claim.model_dump(),
            "scope": "repo" if path.startswith(REPO_DIR) else "path",
            "level": worst(flags),
            "flags": as_dicts(flags),
            "evidence": _evidence(location, source_text),
            "replaces": replaced.model_dump() if replaced else None,
        }

    proposed_rows = [
        {**row(p, t, c, accepted_claims), "change": "edit" if status[p] == "modified" else "new"}
        for p, t, c in proposed
    ]
    # An accepted claim is flagged against the others, and shows what the open
    # proposal would do to it.
    pending = {"removed": "removal", "modified": "edit"}
    accepted_rows = [
        {
            **row(p, t, c, [o for o in accepted_claims if o.id != c.id]),
            "pending": pending.get(status.get(p, "")),
        }
        for p, t, c in accepted
    ]
    for rows in (proposed_rows, accepted_rows):
        rows.sort(key=lambda r: (_rank(r["level"]), -(r["pr"] or 0)))
    return {
        "default_branch": default,
        "pull_request": None
        if pull is None
        else {
            "number": pull["number"],
            "title": pull["title"],
            "url": pull["html_url"],
            "branch": KNOWLEDGE_BRANCH,
            "head": pull["head"]["sha"],
        },
        "claims": proposed_rows,
        "accepted": accepted_rows,
    }


def _read_claims(
    client: GitHubClient, paths: list[str], ref: str
) -> list[tuple[str, str, AcceptedClaim]]:
    """Each claim file in `paths` at `ref` that parses, with its text."""
    texts = client.get_files(paths, ref) if paths else {}
    return [(p, texts[p], c) for p in paths if p in texts and (c := parse_accepted(p, texts[p]))]


def _evidence(location: tuple[str, int] | None, text: str | None) -> dict[str, object] | None:
    if location is None or text is None:
        return None
    file, line = location
    lines = text.splitlines()
    if line > len(lines):
        return None
    start = max(line - 1 - _EVIDENCE_AROUND, 0)
    shown = lines[start : line + _EVIDENCE_AROUND]
    return {
        "file": file,
        "line": line,
        "lines": [{"n": n, "text": t} for n, t in enumerate(shown, start + 1)],
    }


def _rank(level: object) -> int:
    return LEVELS.index(str(level)) if level in LEVELS else len(LEVELS)
