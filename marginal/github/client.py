"""Synchronous GitHub REST API client, gated by `PermissionsConfig`."""

from __future__ import annotations

import base64
import os
import sys
from typing import Literal
from urllib.parse import quote

import requests

from marginal.config.schema import PermissionsConfig
from marginal.github.credentials import require_github_token
from marginal.github.errors import (
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubNotFoundError,
    PermissionDeniedError,
)

# github.com's addresses. GitHub Actions sets the environment variables of the
# same names on every runner, to a GitHub Enterprise Server's on one of those.
GITHUB_API_URL = "https://api.github.com"
GITHUB_SERVER_URL = "https://github.com"

ReviewEvent = Literal["COMMENT", "REQUEST_CHANGES", "APPROVE"]

# Review threads and their resolved state exist only in GitHub's GraphQL API.
_REVIEW_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 1) { nodes { databaseId } } }
      }
    }
  }
}
"""

_RESOLVE_THREAD_MUTATION = """
mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }
"""


# Files `get_files` reads per GraphQL call, well under GitHub's per-query node limit.
_FILES_PER_QUERY = 100


def github_api_url() -> str:
    """The REST API in use: `GITHUB_API_URL`, else github.com's."""
    return (os.environ.get("GITHUB_API_URL") or GITHUB_API_URL).rstrip("/")


def github_server_url() -> str:
    """The web address links point to: `GITHUB_SERVER_URL`, else github.com."""
    return (os.environ.get("GITHUB_SERVER_URL") or GITHUB_SERVER_URL).rstrip("/")


class GitHubClient:
    """Thin wrapper around the GitHub REST API for one `"owner/name"` repo.

    Every read/write method checks the relevant `PermissionsConfig` flag
    before touching the network, and raises `PermissionDeniedError` (no
    request made) if it's off. Construction itself never reads `GITHUB_TOKEN`
    or makes a network call — both happen only once a permitted method is
    actually called.
    """

    def __init__(
        self,
        repo: str,
        permissions: PermissionsConfig,
        *,
        session: requests.Session | None = None,
        base_url: str | None = None,
    ) -> None:
        self._repo = repo
        self._permissions = permissions
        self._session = session or requests.Session()
        self._base_url = (base_url or github_api_url()).rstrip("/")

    # -- reads ---------------------------------------------------------------

    def get_repository(self) -> dict[str, object]:
        """Return the repository's metadata -- a cheap, read-only reachability check."""
        self._require_read("repository")
        return self._request("GET", f"/repos/{self._repo}")

    def get_file(self, path: str, ref: str) -> str | None:
        """Return the text of `path` as of commit `ref`, or `None` if it isn't
        a file there."""
        self._require_read("repository")
        try:
            data = self._request(
                "GET", f"/repos/{self._repo}/contents/{quote(path)}", params={"ref": ref}
            )
        except GitHubNotFoundError:
            return None
        if not isinstance(data, dict) or "content" not in data:
            return None
        return base64.b64decode(str(data["content"])).decode()

    def get_files(self, paths: list[str], ref: str) -> dict[str, str]:
        """The text of each of `paths` that is a text file at commit `ref`,
        read in one GraphQL call per `_FILES_PER_QUERY` files, not one each."""
        self._require_read("repository")
        owner, name = self._repo.split("/", 1)
        texts = {}
        for start in range(0, len(paths), _FILES_PER_QUERY):
            batch = paths[start : start + _FILES_PER_QUERY]
            args = "".join(f", $e{i}: String!" for i in range(len(batch)))
            fields = " ".join(
                f"f{i}: object(expression: $e{i}) {{ ... on Blob {{ text }} }}"
                for i in range(len(batch))
            )
            data = self._graphql(
                f"query($owner: String!, $name: String!{args}) "
                f"{{ repository(owner: $owner, name: $name) {{ {fields} }} }}",
                {"owner": owner, "name": name}
                | {f"e{i}": f"{ref}:{path}" for i, path in enumerate(batch)},
            )
            for i, path in enumerate(batch):
                blob = data["repository"][f"f{i}"]  # null when missing
                if blob and blob.get("text") is not None:  # text is null for binary
                    texts[path] = blob["text"]
        return texts

    def list_files(self, path: str, ref: str) -> list[str]:
        """Every file under folder `path` as of commit `ref`, at any depth, or
        `[]` if it isn't a folder there. One call for `path`, plus one per
        folder directly in it, however many files they hold."""
        self._require_read("repository")
        try:
            entries = self._request(
                "GET", f"/repos/{self._repo}/contents/{path}", params={"ref": ref}
            )
        except GitHubNotFoundError:
            return []
        if not isinstance(entries, list):  # a file, not a folder
            return []
        files = []
        for entry in entries:
            if entry["type"] == "file":
                files.append(str(entry["path"]))
            elif entry["type"] == "dir":
                tree = self._request(
                    "GET",
                    f"/repos/{self._repo}/git/trees/{entry['sha']}",
                    params={"recursive": "1"},
                )
                files += [
                    f"{entry['path']}/{item['path']}"
                    for item in tree["tree"]
                    if item["type"] == "blob"
                ]
                if tree.get("truncated"):  # over GitHub's 100,000 entries per tree
                    print(
                        f"marginal: warning: {entry['path']} has more files than GitHub "
                        "lists at once, so some were left out",
                        file=sys.stderr,
                    )
        return files

    def get_workflow_run(self, run_id: int) -> dict[str, object]:
        """Return GitHub Actions workflow run `run_id`, including its
        `conclusion` (`None` while the run is still in progress)."""
        self._require_read("repository")
        return self._request("GET", f"/repos/{self._repo}/actions/runs/{run_id}")

    def get_pull_request(self, number: int) -> dict[str, object]:
        """Return the pull request's title, body, base/head SHAs, and state."""
        self._require_read("pull_requests")
        return self._request("GET", f"/repos/{self._repo}/pulls/{number}")

    def get_pull_request_files(self, number: int) -> list[dict[str, object]]:
        """Return the PR's changed files, each with its per-file patch.

        Follows every page GitHub returns (up to its own 3000-file-per-PR
        cap) instead of stopping at the first page, so a PR with more files
        than fit on one page isn't silently truncated.
        """
        self._require_read("pull_requests")
        return self._get_all_pages(f"/repos/{self._repo}/pulls/{number}/files")

    def get_issue(self, number: int) -> dict[str, object]:
        """Return issue `number`'s title and body."""
        self._require_read("issues")
        return self._request("GET", f"/repos/{self._repo}/issues/{number}")

    def list_pull_request_commits(self, number: int) -> list[dict[str, object]]:
        """The PR's commits, oldest first (GitHub lists at most 250)."""
        self._require_read("pull_requests")
        return self._get_all_pages(f"/repos/{self._repo}/pulls/{number}/commits")

    def get_compare_files(self, base: str, head: str) -> list[dict[str, object]]:
        """Return the files changed between commits `base` and `head`, in the
        same shape as `get_pull_request_files`.

        One request: GitHub's compare API returns at most 300 files and
        doesn't page them.
        """
        self._require_read("repository")
        data = self._request("GET", f"/repos/{self._repo}/compare/{base}...{head}")
        return data.get("files", [])

    def list_review_comments(self, number: int) -> list[dict[str, object]]:
        """Return every inline review comment on the PR, across all pages."""
        self._require_read("pull_requests")
        return self._get_all_pages(f"/repos/{self._repo}/pulls/{number}/comments")

    def list_reviews(self, number: int) -> list[dict[str, object]]:
        """Return every review submitted on the PR, across all pages."""
        self._require_read("pull_requests")
        return self._get_all_pages(f"/repos/{self._repo}/pulls/{number}/reviews")

    def list_issue_comments(self, number: int) -> list[dict[str, object]]:
        """Return every top-level (non-review) comment on the PR, across all pages."""
        self._require_read("pull_requests")
        return self._get_all_pages(f"/repos/{self._repo}/issues/{number}/comments")

    def get_permission(self, login: str) -> str:
        """`login`'s permission on the repository: `admin`, `write`, `read` or
        `none` (GitHub reports `maintain` as `write` and `triage` as `read`)."""
        self._require_read("repository")
        try:
            data = self._request(
                "GET", f"/repos/{self._repo}/collaborators/{quote(login, safe='')}/permission"
            )
        except GitHubNotFoundError:
            return "none"
        return str(data.get("permission", "none"))

    def list_review_threads(self, number: int) -> list[dict[str, object]]:
        """Return every review thread on the PR as `{"id", "is_resolved",
        "comment_id"}`, where `comment_id` is the REST id of the thread's first
        comment -- the id `list_review_comments` reports for it."""
        self._require_read("pull_requests")
        owner, name = self._repo.split("/", 1)
        threads: list[dict[str, object]] = []
        cursor = None
        while True:
            data = self._graphql(
                _REVIEW_THREADS_QUERY,
                {"owner": owner, "name": name, "number": number, "cursor": cursor},
            )
            page = data["repository"]["pullRequest"]["reviewThreads"]
            threads += [
                {
                    "id": node["id"],
                    "is_resolved": node["isResolved"],
                    "comment_id": next((c["databaseId"] for c in node["comments"]["nodes"]), None),
                }
                for node in page["nodes"]
            ]
            if not page["pageInfo"]["hasNextPage"]:
                return threads
            cursor = page["pageInfo"]["endCursor"]

    # -- writes ----------------------------------------------------------------

    def create_review(
        self,
        number: int,
        body: str,
        event: ReviewEvent,
        comments: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """Submit inline `comments`, an overall `body`, and a decision `event`
        as one GitHub "create a review" call.

        Requires `permissions.write.comments`. `event="APPROVE"` additionally
        requires `permissions.write.approve`, independent of `write.comments`.
        """
        self._require_write("comments")
        if event == "APPROVE" and not self._permissions.write.approve:
            raise PermissionDeniedError(
                "create_review(event='APPROVE') requires permissions.write.approve"
            )
        payload = {"body": body, "event": event, "comments": comments or []}
        return self._request("POST", f"/repos/{self._repo}/pulls/{number}/reviews", json=payload)

    def create_file_comment(
        self, number: int, body: str, commit_id: str, path: str
    ) -> dict[str, object]:
        """Post `body` as a review comment on the whole of `path`, not one line.

        GitHub's "create a review" `comments` can't be file-level, so this is
        its own call. Requires `permissions.write.comments`, like `create_review`.
        """
        self._require_write("comments")
        payload = {"body": body, "commit_id": commit_id, "path": path, "subject_type": "file"}
        return self._request("POST", f"/repos/{self._repo}/pulls/{number}/comments", json=payload)

    def update_review(self, number: int, review_id: int, body: str) -> dict[str, object]:
        """Replace the body of review `review_id`, one this token's account posted.

        Requires `permissions.write.comments`, like `create_review`.
        """
        self._require_write("comments")
        return self._request(
            "PUT", f"/repos/{self._repo}/pulls/{number}/reviews/{review_id}", json={"body": body}
        )

    def reply_to_review_comment(self, number: int, comment_id: int, body: str) -> dict[str, object]:
        """Post `body` as a reply in the thread of review comment `comment_id`.

        Requires `permissions.write.comments`, like `create_review`.
        """
        self._require_write("comments")
        return self._request(
            "POST",
            f"/repos/{self._repo}/pulls/{number}/comments/{comment_id}/replies",
            json={"body": body},
        )

    def create_issue_comment(self, number: int, body: str) -> dict[str, object]:
        """Post `body` as a top-level comment on PR `number`.

        Requires `permissions.write.comments`.
        """
        self._require_write("comments")
        return self._request(
            "POST", f"/repos/{self._repo}/issues/{number}/comments", json={"body": body}
        )

    def update_issue_comment(self, comment_id: int, body: str) -> dict[str, object]:
        """Replace the body of top-level comment `comment_id`.

        Requires `permissions.write.comments`.
        """
        self._require_write("comments")
        return self._request(
            "PATCH", f"/repos/{self._repo}/issues/comments/{comment_id}", json={"body": body}
        )

    def get_branch_sha(self, branch: str) -> str | None:
        """The commit `branch` points at, or `None` if there's no such branch."""
        self._require_read("repository")
        try:
            ref = self._request("GET", f"/repos/{self._repo}/git/ref/heads/{branch}")
        except GitHubNotFoundError:
            return None
        return str(ref["object"]["sha"])

    def set_branch(self, branch: str, sha: str) -> None:
        """Point `branch` at commit `sha`, creating it or moving it (by force).

        Requires `permissions.write.push`.
        """
        self._require_write("push")
        if self.get_branch_sha(branch) is None:
            self._request(
                "POST",
                f"/repos/{self._repo}/git/refs",
                json={"ref": f"refs/heads/{branch}", "sha": sha},
            )
        else:
            self._request(
                "PATCH",
                f"/repos/{self._repo}/git/refs/heads/{branch}",
                json={"sha": sha, "force": True},
            )

    def create_file(self, path: str, text: str, branch: str, message: str) -> None:
        """Commit a new file `path` holding `text` to `branch`.

        Requires `permissions.write.push`.
        """
        self._require_write("push")
        self._request(
            "PUT",
            # `#` or `?` in a file name would otherwise end the URL's path.
            f"/repos/{self._repo}/contents/{quote(path)}",
            json={
                "message": message,
                "content": base64.b64encode(text.encode()).decode(),
                "branch": branch,
            },
        )

    def delete_file(self, path: str, branch: str, message: str) -> None:
        """Commit the deletion of file `path` from `branch`.

        Requires `permissions.write.push`.
        """
        self._require_write("push")
        url = f"/repos/{self._repo}/contents/{quote(path)}"
        # GitHub deletes a file only given the blob it holds now.
        blob = self._request("GET", url, params={"ref": branch})
        self._request(
            "DELETE", url, json={"message": message, "sha": blob["sha"], "branch": branch}
        )

    def update_file(self, path: str, text: str, branch: str, message: str) -> None:
        """Commit `text` as the new content of existing file `path` on `branch`.

        Requires `permissions.write.push`.
        """
        self._require_write("push")
        url = f"/repos/{self._repo}/contents/{quote(path)}"
        # GitHub replaces a file only given the blob it holds now.
        blob = self._request("GET", url, params={"ref": branch})
        self._request(
            "PUT",
            url,
            json={
                "message": message,
                "content": base64.b64encode(text.encode()).decode(),
                "sha": blob["sha"],
                "branch": branch,
            },
        )

    def list_pull_requests(self, head: str) -> list[dict[str, object]]:
        """The newest 100 pull requests from this repo's branch `head`, open
        or closed, newest first."""
        self._require_read("pull_requests")
        owner = self._repo.split("/", 1)[0]
        return self._request(
            "GET",
            f"/repos/{self._repo}/pulls",
            params={"head": f"{owner}:{head}", "state": "all", "per_page": 100},
        )

    def list_recent_pull_requests(self, page: int = 1) -> list[dict[str, object]]:
        """One page of 100 pull requests, open or closed, most recently updated
        first; an empty list past the last page."""
        self._require_read("pull_requests")
        return self._request(
            "GET",
            f"/repos/{self._repo}/pulls",
            params={
                "state": "all",
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
                "page": page,
            },
        )

    def create_pull_request(self, head: str, base: str, title: str, body: str) -> dict[str, object]:
        """Open a pull request from branch `head` into `base`.

        Requires `permissions.write.push`: it only ever carries what marginal pushed.
        """
        self._require_write("push")
        return self._request(
            "POST",
            f"/repos/{self._repo}/pulls",
            json={"head": head, "base": base, "title": title, "body": body},
        )

    def add_labels(self, number: int, labels: list[str]) -> list[dict[str, object]]:
        """Add `labels` to PR `number`, keeping the labels it already has.

        Requires `permissions.write.labels`.
        """
        self._require_write("labels")
        return self._request(
            "POST", f"/repos/{self._repo}/issues/{number}/labels", json={"labels": labels}
        )

    def remove_label(self, number: int, name: str) -> None:
        """Remove label `name` from PR `number`; one that's already gone is
        not an error. Requires `permissions.write.labels`."""
        self._require_write("labels")
        try:
            self._request(
                "DELETE", f"/repos/{self._repo}/issues/{number}/labels/{quote(name, safe='')}"
            )
        except GitHubNotFoundError:
            pass

    def create_check_run(
        self, head_sha: str, conclusion: str, output: dict[str, str]
    ) -> dict[str, object]:
        """Post a completed `marginal` check run on `head_sha`. Requires
        `permissions.write.checks`; GitHub only lets an app token (the Actions
        `GITHUB_TOKEN`) create one."""
        self._require_write("checks")
        return self._request(
            "POST",
            f"/repos/{self._repo}/check-runs",
            json={
                "name": "marginal",
                "head_sha": head_sha,
                "status": "completed",
                "conclusion": conclusion,
                "output": output,
            },
        )

    def resolve_review_thread(self, thread_id: str) -> None:
        """Mark review thread `thread_id` resolved, as the "Resolve conversation"
        button does. Requires `permissions.write.comments`."""
        self._require_write("comments")
        self._graphql(_RESOLVE_THREAD_MUTATION, {"id": thread_id})

    # -- internals ---------------------------------------------------------

    def _require_read(self, flag: str) -> None:
        if not getattr(self._permissions.read, flag):
            raise PermissionDeniedError(f"this operation requires permissions.read.{flag}")

    def _require_write(self, flag: str) -> None:
        if not getattr(self._permissions.write, flag):
            raise PermissionDeniedError(f"this operation requires permissions.write.{flag}")

    def _get_all_pages(self, path: str) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        page = 1
        while True:
            batch = self._request("GET", path, params={"per_page": 100, "page": page})
            items.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return items

    def _graphql(self, query: str, variables: dict[str, object]) -> dict[str, object]:
        # GraphQL reports failures as HTTP 200 with an `errors` list.
        # Actions sets GITHUB_GRAPHQL_URL, GHES included; outside Actions, GitHub
        # Enterprise Server serves it at /api/graphql, beside /api/v3.
        graphql = os.environ.get("GITHUB_GRAPHQL_URL")
        if graphql:
            url = graphql.rstrip("/").removesuffix("/graphql")
        elif self._base_url.endswith("/api/v3"):
            url = self._base_url.removesuffix("/v3")
        else:
            url = self._base_url
        result = self._request(
            "POST", "/graphql", json={"query": query, "variables": variables}, base_url=url
        )
        if result.get("errors"):
            messages = "; ".join(str(e.get("message", e)) for e in result["errors"])
            raise GitHubAPIError(200, messages)
        return result["data"]

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, object] | None = None,
        params: dict[str, object] | None = None,
        base_url: str | None = None,
    ) -> object:
        token = require_github_token()
        response = self._session.request(
            method,
            f"{base_url or self._base_url}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            json=json,
            params=params,
        )
        if response.status_code == 401:
            raise GitHubAuthenticationError("GitHub rejected the configured GITHUB_TOKEN")
        if response.status_code == 404:
            raise GitHubNotFoundError(response.status_code, _error_message(response))
        if not response.ok:
            raise GitHubAPIError(response.status_code, _error_message(response))
        return response.json()


def _error_message(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text
    if isinstance(data, dict) and "message" in data:
        return str(data["message"])
    return response.text
