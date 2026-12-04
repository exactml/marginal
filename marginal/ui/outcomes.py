"""Outcomes for `marginal ui`: each PR marginal reviewed, with its review rounds
and findings, synced from GitHub into a local cache file.

Reading a month of PRs takes several GitHub calls each (minutes for this
repo), so a page never waits on it: a sync runs in the background, reads a
few PRs at a time, and later syncs re-read only the PRs updated since.
GitHub stays the source of truth; deleting the cache only costs a full sync.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path

from marginal.cli.propose import trusted_author
from marginal.cli.stats import _pr_cost, _runs, _updated_since, finding_rows
from marginal.github.client import GitHubClient
from marginal.github.errors import GitHubError
from marginal.review.cost import usage_in
from marginal.review.render import calls_in, is_review_summary

# Bumped when a record's shape changes, so an older cache is read afresh.
_CACHE_VERSION = 4
# PRs read at once: each is a few sequential calls, so this is most of the speed-up.
_WORKERS = 4


def cache_path(repo: str) -> Path:
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return root / "marginal" / "ui" / f"{repo.replace('/', '__')}.json"


def pr_record(
    client: GitHubClient, pr: dict[str, object], trusted: Callable[[dict[str, object]], bool]
) -> dict[str, object]:
    """One PR's review rounds and findings. A PR marginal never reviewed keeps
    its number, title and link (`reviewed: False`), so it can still be found."""
    number = int(pr["number"])
    state = "merged" if pr.get("merged_at") else str(pr.get("state"))
    base = {
        "number": number,
        "title": pr.get("title"),
        "url": pr.get("html_url"),
        "author": (pr.get("user") or {}).get("login"),
        "state": state,
        "created_at": pr.get("created_at"),
        "updated_at": pr.get("updated_at"),
        "merged_at": pr.get("merged_at"),
    }
    summaries = [
        r.get("body")
        for r in client.list_reviews(number)
        if is_review_summary(r.get("body")) and trusted(r)
    ]
    if not summaries:
        return {
            **base,
            "reviewed": False,
            "reviews": 0,
            "runs": [],
            "usage": {},
            "cost_usd": None,
            "findings": [],
        }
    findings = finding_rows(
        client.list_review_comments(number), client.list_review_threads(number), trusted
    )
    # The highest running count marks the summary with the newest cost totals.
    usage = usage_in(max(reversed(summaries), key=calls_in))
    return {
        **base,
        "reviewed": True,
        # Reviews before the count existed have no marker: each counts as one.
        "reviews": max(map(calls_in, summaries)) or len(summaries),
        "runs": _runs(summaries),
        # By `provider:model:effort`; empty when the reviews predate cost records.
        "usage": usage,
        # None when unrecorded, or when a call has no price (a partial sum would understate it).
        "cost_usd": _pr_cost(usage),
        "findings": findings,
    }


class Throttled(Exception):
    """Too many direct lookups; `retry_after` is in seconds."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"too many lookups; try again in {retry_after:.0f}s")
        self.retry_after = retry_after


class Throttle:
    """At most `per_minute` calls in any 60 seconds, and `min_gap` seconds apart,
    so typing PR numbers can't spend the token's rate limit."""

    def __init__(self, per_minute: int = 20, min_gap: float = 1.0, clock=None) -> None:
        self._clock = clock or time.monotonic
        self._per_minute = per_minute
        self._min_gap = min_gap
        self._calls: list[float] = []
        self._lock = threading.Lock()

    def take(self) -> None:
        """Count one call, or raise `Throttled` without counting it."""
        with self._lock:
            now = self._clock()
            self._calls = [t for t in self._calls if now - t < 60]
            waits = []
            if self._calls and now - self._calls[-1] < self._min_gap:
                waits.append(self._min_gap - (now - self._calls[-1]))
            if len(self._calls) >= self._per_minute:
                waits.append(60 - (now - self._calls[0]))
            if waits:
                raise Throttled(max(waits))
            self._calls.append(now)


class OutcomesSync:
    """The cached PR records for one repo, and the background sync that keeps
    them current. `client` makes a GitHub client; each sync worker gets its own."""

    def __init__(
        self,
        repo: str,
        client: Callable[[], GitHubClient],
        *,
        days: int = 30,
        path: Path | None = None,
        throttle: Throttle | None = None,
    ) -> None:
        self.repo = repo
        self.days = days
        self._client = client
        self._path = path or cache_path(repo)
        self._lock = threading.Lock()
        # A lookup and a sync can save at once: one at a time, newest state last.
        self._save_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._progress: dict[str, object] | None = None
        self._error: str | None = None
        self._cache = self._load()
        # Shared across repos when given: lookups spend one token's rate limit.
        self._throttle = throttle or Throttle()

    def snapshot(self) -> dict[str, object]:
        """The reviewed PRs updated in the window, newest first, and the sync's state."""
        since = (datetime.now(UTC) - timedelta(days=self.days)).isoformat()
        with self._lock:
            prs = [
                {**entry["record"], "repo": self.repo}
                for entry in self._cache["prs"].values()
                if entry["record"] and str(entry["updated_at"]) >= since[:19]
            ]
            return {
                "repo": self.repo,
                "days": self.days,
                "synced_at": self._cache["synced_at"],
                "syncing": dict(self._progress) if self._progress else None,
                "error": self._error,
                "prs": sorted(prs, key=lambda p: (str(p["updated_at"]), p["number"]), reverse=True),
            }

    def start(self) -> bool:
        """Start a sync in the background, unless one is running."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            # Set before the thread runs, so a snapshot taken right after
            # `start` already says a sync is on and the page keeps polling.
            self._progress = {"done": 0, "total": None}
            self._thread = threading.Thread(target=self.sync, daemon=True)
            self._thread.start()
            return True

    def lookup(self, number: int) -> dict[str, object]:
        """PR `number`'s record, from the cache or, if it's not there (say,
        older than the window), read from GitHub under the throttle and cached.
        Raises `Throttled`, `GitHubError`."""
        with self._lock:
            entry = self._cache["prs"].get(str(number))
        if entry is not None and entry["record"] is not None:
            return {**entry["record"], "repo": self.repo}
        self._throttle.take()
        client = self._client()
        pr = client.get_pull_request(number)
        record = pr_record(client, pr, trusted_author(client))
        with self._lock:
            self._cache["prs"][str(number)] = {"updated_at": pr["updated_at"], "record": record}
        self._save()
        return {**record, "repo": self.repo}

    @property
    def never_synced(self) -> bool:
        return self._cache["synced_at"] is None

    def sync(self) -> None:
        """Re-read every PR updated in the window whose `updated_at` changed
        since the last sync, a few at a time, and save the cache."""
        with self._lock:
            self._progress = {"done": 0, "total": None}
            self._error = None
        try:
            client = self._client()
            since = datetime.now(UTC) - timedelta(days=self.days)
            recent = list(_updated_since(client, since))
            with self._lock:
                known = {n: e["updated_at"] for n, e in self._cache["prs"].items()}
                # Resolving a thread by hand may not touch the PR's `updated_at`,
                # so a PR with open findings is read again every sync.
                unsettled = {
                    n
                    for n, e in self._cache["prs"].items()
                    if e["record"] and any(f["outcome"] == "open" for f in e["record"]["findings"])
                }
            todo = [
                pr
                for pr in recent
                if known.get(str(pr["number"])) != pr["updated_at"]
                or str(pr["number"]) in unsettled
            ]
            with self._lock:
                self._progress = {"done": 0, "total": len(todo)}
            local = threading.local()

            def read(pr: dict[str, object]) -> tuple[dict[str, object], dict | None]:
                if not hasattr(local, "client"):
                    local.client = self._client()
                    local.trusted = trusted_author(local.client)
                return pr, pr_record(local.client, pr, local.trusted)

            with ThreadPoolExecutor(_WORKERS) as pool:
                futures = [pool.submit(read, pr) for pr in todo]
                for future in as_completed(futures):
                    try:
                        pr, record = future.result()
                    except BaseException:
                        # Stop the reads not started yet: past a rate limit they'd only fail too.
                        pool.shutdown(wait=False, cancel_futures=True)
                        raise
                    with self._lock:
                        # Unreviewed PRs are kept too, so they aren't read again.
                        self._cache["prs"][str(pr["number"])] = {
                            "updated_at": pr["updated_at"],
                            "record": record,
                        }
                        self._progress["done"] += 1
            with self._lock:
                self._cache["synced_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            self._save()
        except Exception as exc:  # a background thread has no one else to report to
            with self._lock:
                self._error = (
                    str(exc) if isinstance(exc, GitHubError) else f"{type(exc).__name__}: {exc}"
                )
            self._save()  # keep what was read before the error
        finally:
            with self._lock:
                self._progress = None

    def _load(self) -> dict[str, object]:
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or data.get("version") != _CACHE_VERSION:
            return {"version": _CACHE_VERSION, "synced_at": None, "prs": {}}
        return data

    def _save(self) -> None:
        with self._save_lock:
            with (
                self._lock
            ):  # read under the save lock, so a later save never loses to an older one
                text = json.dumps(self._cache)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(text)
            tmp.replace(self._path)  # a crash mid-write never leaves half a file
