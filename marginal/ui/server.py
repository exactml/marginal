"""The `marginal ui` web app: a JSON API over GitHub plus the prebuilt frontend.

It runs on the user's machine with the user's token, and its writes commit to
the knowledge PR, so it guards them: only `localhost` hosts are served (no DNS
rebinding), and a write must carry the `X-Marginal-UI` header, which a page on
another origin can't send without a CORS preflight this app never grants.
"""

from __future__ import annotations

from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from marginal.cli.propose import KNOWLEDGE_BRANCH, open_knowledge_pr, prepare_knowledge_branch
from marginal.context.knowledge import parse_accepted
from marginal.github.client import GitHubClient, github_server_url
from marginal.github.errors import GitHubError, GitHubNotFoundError
from marginal.ui.outcomes import OutcomesSync, Throttled
from marginal.ui.proposals import load_proposals

STATIC_DIR = Path(__file__).parent / "static"
WRITE_HEADER = "x-marginal-ui"
LOCAL_HOSTS = ["127.0.0.1", "localhost", "::1"]


def create_app(
    repos: dict[str, GitHubClient],
    static_dir: Path = STATIC_DIR,
    outcomes: dict[str, OutcomesSync] | None = None,
) -> Starlette:
    """The app over one or more repositories, by `owner/name`. Each request
    names its repository (`?repo=` or the JSON body's `repo`); the first is
    the default. Outcomes merge across them, each PR labelled with its repo."""
    caches: dict[str, dict[str, object]] = {repo: {} for repo in repos}
    default = next(iter(repos))

    def proposals(repo: str) -> dict[str, object]:
        cache = caches[repo]
        if "proposals" not in cache:
            cache["proposals"] = {
                "repo": repo,
                "server_url": github_server_url(),
                **load_proposals(repos[repo]),
            }
        return cache["proposals"]  # type: ignore[return-value]

    def repo_of(request: Request, body: object = None) -> str | None:
        repo = (body.get("repo") if isinstance(body, dict) else None) or request.query_params.get(
            "repo", default
        )
        return repo if isinstance(repo, str) and repo in repos else None

    async def get_repos(request: Request) -> JSONResponse:
        return JSONResponse({"repos": list(repos)})

    async def get_proposals(request: Request) -> JSONResponse:
        repo = repo_of(request)
        if repo is None:
            return _unknown_repo()
        if request.query_params.get("refresh"):
            caches[repo].clear()
        try:
            return JSONResponse(await run_in_threadpool(proposals, repo))
        except GitHubError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)

    async def reject(request: Request) -> JSONResponse:
        """Reject a proposed claim (`intent: reject`, the default) or propose
        removing an accepted one (`intent: remove`). Both share a file when the
        proposal edits an accepted claim, so the page says which it means."""
        repo, path, error = await _claim_path(request, repo_of, proposals)
        if error:
            return error
        client, data = repos[repo], proposals(repo)
        intent = (await request.json()).get("intent", "reject")
        claim_id = Path(path).stem
        proposed = next((c for c in data["claims"] if c["path"] == path), None)
        accepted = next((c for c in data["accepted"] if c["path"] == path), None)
        if intent == "remove" and accepted is not None:
            message = f"Remove accepted claim {claim_id} (marginal ui)"

            def write() -> None:
                client.delete_file(path, KNOWLEDGE_BRANCH, message)

        elif intent == "reject" and proposed is not None and accepted is not None:
            # Rejecting an edit keeps the accepted claim: put its text back.
            message = f"Reject the edit to claim {claim_id} (marginal ui)"

            def write() -> None:
                client.update_file(path, str(accepted["text"]), KNOWLEDGE_BRANCH, message)

        elif intent == "reject" and proposed is not None:
            message = f"Reject claim {claim_id} (marginal ui)"

            def write() -> None:
                client.delete_file(path, KNOWLEDGE_BRANCH, message)

        else:
            return JSONResponse({"error": f"can't {intent} {path}"}, status_code=400)
        return _commit(caches[repo], lambda: _on_knowledge_branch(client, data, write))

    async def edit(request: Request) -> JSONResponse:
        repo, path, error = await _claim_path(request, repo_of, proposals)
        if error:
            return error
        client = repos[repo]
        text = (await request.json()).get("text")
        if not isinstance(text, str) or parse_accepted(path, text) is None:
            return JSONResponse(
                {"error": "not a valid claim: needs repo, kind (rule or decision), statement"},
                status_code=400,
            )
        claim_id = Path(path).stem
        message = f"Edit claim {claim_id} (marginal ui)"

        def write() -> None:
            try:
                client.update_file(path, text, KNOWLEDGE_BRANCH, message)
            except GitHubNotFoundError:
                # An accepted claim the knowledge branch doesn't hold yet.
                client.create_file(path, text, KNOWLEDGE_BRANCH, message)

        return _commit(caches[repo], lambda: _on_knowledge_branch(client, proposals(repo), write))

    auto_synced: list[bool] = []

    async def get_outcomes(request: Request) -> JSONResponse:
        if not outcomes:
            return JSONResponse({"error": "outcomes aren't available"}, status_code=404)
        if not auto_synced:
            # The first visit fills each empty cache; once per run, so a failed
            # sync isn't retried on every page load (`r` retries it).
            auto_synced.append(True)
            for sync in outcomes.values():
                if sync.never_synced:
                    sync.start()
        return JSONResponse(_merged([sync.snapshot() for sync in outcomes.values()]))

    async def sync_outcomes(request: Request) -> JSONResponse:
        # Guarded like a write: it spends the token's API calls.
        if request.headers.get(WRITE_HEADER) != "1":
            return JSONResponse({"error": f"missing {WRITE_HEADER} header"}, status_code=403)
        if not outcomes:
            return JSONResponse({"error": "outcomes aren't available"}, status_code=404)
        return JSONResponse({"started": any([sync.start() for sync in outcomes.values()])})

    async def get_session(request: Request) -> JSONResponse:
        if not outcomes:
            return JSONResponse({"error": "sessions aren't available"}, status_code=404)
        repo = repo_of(request)
        if repo is None:
            return _unknown_repo()
        number = int(request.path_params["number"])
        try:
            # Off the event loop: a GitHub read takes seconds and mustn't stall the page.
            record = await run_in_threadpool(outcomes[repo].lookup, number)
        except Throttled as exc:
            return JSONResponse(
                {"error": str(exc)},
                status_code=429,
                headers={"Retry-After": str(max(1, round(exc.retry_after)))},
            )
        except GitHubNotFoundError:
            return JSONResponse(
                {"error": f"#{number} isn't a pull request in {repo}"}, status_code=404
            )
        except GitHubError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        return JSONResponse(record)

    routes = [
        Route("/api/repos", get_repos),
        Route("/api/outcomes", get_outcomes),
        Route("/api/sessions/{number:int}", get_session),
        Route("/api/outcomes/sync", sync_outcomes, methods=["POST"]),
        Route("/api/proposals", get_proposals),
        Route("/api/claims/reject", reject, methods=["POST"]),
        Route("/api/claims/edit", edit, methods=["POST"]),
    ]
    if (static_dir / "index.html").is_file():
        routes.append(Mount("/", StaticFiles(directory=static_dir, html=True)))
    else:
        routes.append(Route("/", _not_built))
    return Starlette(
        routes=routes, middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)]
    )


def _merged(snapshots: list[dict[str, object]]) -> dict[str, object]:
    """One outcomes view over several repositories' snapshots: every PR (each
    labelled with its repo), newest first; synced when all are; syncing while
    any is, with the progress summed."""
    syncing = [s["syncing"] for s in snapshots if s["syncing"]]
    totals = [p.get("total") for p in syncing]
    prs = [pr for s in snapshots for pr in s["prs"]]  # type: ignore[union-attr]
    synced = [s["synced_at"] for s in snapshots]
    return {
        "repos": [s["repo"] for s in snapshots],
        "days": snapshots[0]["days"],
        "synced_at": None if None in synced else min(synced),  # type: ignore[type-var]
        "syncing": {
            "done": sum(p.get("done", 0) for p in syncing),
            "total": None if None in totals else sum(totals),
        }
        if syncing
        else None,
        "error": "; ".join(f"{s['repo']}: {s['error']}" for s in snapshots if s["error"]) or None,
        "prs": sorted(prs, key=lambda p: str(p["updated_at"]), reverse=True),
    }


def _unknown_repo() -> JSONResponse:
    return JSONResponse({"error": "not a repository this UI was started with"}, status_code=404)


def _on_knowledge_branch(client: GitHubClient, data: dict[str, object], write) -> None:
    """Make `write`'s commit on the knowledge branch. Changes to accepted claims
    go through the knowledge PR too, never straight to the default branch, so
    with none open the branch is prepared as `marginal propose` does and the
    PR opened after the commit (GitHub won't open one without a change)."""
    if data["pull_request"] is not None:
        write()
        return
    base = str(data["default_branch"])
    pull, _ = prepare_knowledge_branch(client, base)
    write()
    if pull is None:
        open_knowledge_pr(client, base)


async def _claim_path(request: Request, repo_of, proposals) -> tuple[str, str, JSONResponse | None]:
    """The repository and the proposed or accepted claim file a write names, or
    the error to answer with. Only claim files can be written, never any other path."""
    if request.headers.get(WRITE_HEADER) != "1":
        return "", "", JSONResponse({"error": f"missing {WRITE_HEADER} header"}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        return "", "", JSONResponse({"error": "expected a JSON body"}, status_code=400)
    repo = repo_of(request, body)
    if repo is None:
        return "", "", _unknown_repo()
    path = body.get("path") if isinstance(body, dict) else None
    try:
        data = proposals(repo)
        known = {c["path"] for c in data["claims"] + data["accepted"]}
    except GitHubError as exc:
        return "", "", JSONResponse({"error": str(exc)}, status_code=502)
    if path not in known:
        return "", "", JSONResponse({"error": "not a proposed or accepted claim"}, status_code=404)
    return repo, str(path), None


def _commit(cache: dict[str, object], write) -> JSONResponse:
    try:
        write()
    except GitHubError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    cache.clear()  # the next read shows the branch as it is now
    return JSONResponse({"ok": True})


async def _not_built(request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        "marginal ui's frontend isn't built. In a source checkout run:\n\n"
        "  cd marginal-ui && npm ci && npm run build\n",
        status_code=503,
    )
