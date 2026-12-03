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
    """The open knowledge PR's claims, worst-flagged first, as JSON-ready data."""
    default = str(client.get_repository()["default_branch"])
    accepted = _accepted(client, default)
    pull = next(
        (p for p in client.list_pull_requests(KNOWLEDGE_BRANCH) if p["state"] == "open"), None
    )
    result: dict[str, object] = {
        "default_branch": default,
        "accepted": len(accepted),
        "pull_request": None,
        "claims": [],
    }
    if pull is None:
        return result
    head = str(pull["head"]["sha"])
    paths = [
        str(f["filename"])
        for f in client.get_pull_request_files(int(pull["number"]))
        if f["status"] != "removed" and is_claim_file(str(f["filename"]))
    ]
    texts = client.get_files(paths, head) if paths else {}
    parsed = [(p, parse_accepted(p, texts[p])) for p in paths if p in texts]
    claims = [(p, c) for p, c in parsed if c is not None]
    sources = sorted({loc[0] for _, c in claims if (loc := source_location(c.source))})
    source_texts = client.get_files(sources, default) if sources else {}
    by_id = {c.id: c for c in accepted}

    rows = []
    for path, claim in claims:
        location = source_location(claim.source)
        source_text = source_texts.get(location[0]) if location else None
        flags = flags_for(claim, path, accepted, source_text)
        replaced = by_id.get(claim.supersedes or "")
        rows.append(
            {
                "path": path,
                "text": texts[path],
                **claim.model_dump(),
                "scope": "repo" if path.startswith(f"{KNOWLEDGE_DIR}/repo/") else "path",
                "level": worst(flags),
                "flags": as_dicts(flags),
                "evidence": _evidence(location, source_text),
                "replaces": replaced.model_dump() if replaced else None,
            }
        )
    rows.sort(key=lambda r: (_rank(r["level"]), -(r["pr"] or 0)))
    result["pull_request"] = {
        "number": pull["number"],
        "title": pull["title"],
        "url": pull["html_url"],
        "branch": KNOWLEDGE_BRANCH,
        "head": head,
    }
    result["claims"] = rows
    return result


def _accepted(client: GitHubClient, ref: str) -> list[AcceptedClaim]:
    files = [f for f in client.list_files(KNOWLEDGE_DIR, ref) if is_claim_file(f)]
    texts = client.get_files(files, ref) if files else {}
    return [c for f in files if f in texts and (c := parse_accepted(f, texts[f]))]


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
