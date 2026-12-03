from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from marginal.github.errors import GitHubAPIError
from marginal.review.dedup import fingerprint_marker
from marginal.review.render import REVIEW_HEADING
from marginal.ui.outcomes import OutcomesSync, pr_record

_BOT = {"login": "github-actions[bot]", "type": "Bot"}
NOW = datetime.now(UTC)


def _pr(number, updated, merged=True):
    return {
        "number": number,
        "title": f"PR {number}",
        "html_url": f"https://github.com/acme/shop/pull/{number}",
        "user": {"login": "octocat"},
        "state": "closed",
        "created_at": (NOW - timedelta(days=3)).isoformat(),
        "updated_at": updated,
        "merged_at": updated if merged else None,
    }


def _client(prs, reviewed=(1, 2)):
    client = MagicMock()
    client.list_recent_pull_requests.side_effect = lambda page: prs if page == 1 else []
    client.list_reviews.side_effect = lambda n: (
        [{"body": f"{REVIEW_HEADING}\n\nok", "user": _BOT}] if n in reviewed else []
    )
    finding = {
        "id": 11,
        "body": f"🟠 **High**\n\nThe cap is gone.\n{fingerprint_marker('0' * 16)}",
        "user": _BOT,
        "path": "shop/pricing.py",
        "line": 24,
        "html_url": "u",
    }
    client.list_review_comments.return_value = [finding]
    client.list_review_threads.return_value = []
    return client


def test_a_pr_record_holds_its_rounds_and_findings():
    record = pr_record(_client([]), _pr(1, NOW.isoformat()), lambda _: True)

    assert record["number"] == 1 and record["state"] == "merged" and record["reviews"] == 1
    (finding,) = record["findings"]
    assert (finding["severity"], finding["outcome"], finding["path"]) == (
        "high",
        "open",
        "shop/pricing.py",
    )
    assert finding["message"] == "The cap is gone."


def test_an_unreviewed_pr_has_no_record():
    assert pr_record(_client([], reviewed=()), _pr(3, NOW.isoformat()), lambda _: True) is None


def test_a_sync_reads_only_prs_updated_since_the_last_one_and_survives_a_restart(tmp_path):
    recent = NOW.isoformat()
    prs = [_pr(1, recent), _pr(2, recent), _pr(3, recent)]
    client = _client(prs)
    cache = tmp_path / "cache.json"

    first = OutcomesSync("acme/shop", lambda: client, path=cache)
    first.sync()
    assert [p["number"] for p in first.snapshot()["prs"]] == [2, 1]  # 3 wasn't reviewed
    assert client.list_reviews.call_count == 3

    # A restart reads the cache; only the PR updated since is read again.
    prs[1] = _pr(2, (NOW + timedelta(minutes=5)).isoformat())
    second = OutcomesSync("acme/shop", lambda: client, path=cache)
    assert len(second.snapshot()["prs"]) == 2 and not second.never_synced
    second.sync()
    # PR 2 changed; PR 1 is unchanged but read again for its open finding; 3 is skipped.
    assert client.list_reviews.call_count == 5


def test_prs_outside_the_window_are_left_out(tmp_path):
    old = (NOW - timedelta(days=40)).isoformat()
    sync = OutcomesSync("acme/shop", lambda: _client([_pr(1, old)]), days=30, path=tmp_path / "c")
    sync.sync()
    assert sync.snapshot()["prs"] == []


def test_a_github_error_is_reported_and_keeps_what_was_read(tmp_path):
    client = _client([_pr(1, NOW.isoformat())])
    client.list_recent_pull_requests.side_effect = GitHubAPIError(502, "Bad Gateway")
    sync = OutcomesSync("acme/shop", lambda: client, path=tmp_path / "c")

    sync.sync()

    snapshot = sync.snapshot()
    assert "Bad Gateway" in snapshot["error"] and snapshot["syncing"] is None


def test_a_cache_from_another_version_is_read_afresh(tmp_path):
    cache = tmp_path / "c.json"
    cache.write_text('{"version": 0, "synced_at": "x", "prs": {"1": {}}}')
    assert OutcomesSync("acme/shop", lambda: _client([]), path=cache).never_synced


def test_an_unexpected_error_is_reported_and_keeps_what_was_read(tmp_path):
    prs = [_pr(1, NOW.isoformat()), _pr(2, NOW.isoformat())]
    client = _client(prs)
    client.list_review_threads.side_effect = [[], KeyError("comment_id")] * 2
    cache = tmp_path / "c.json"
    sync = OutcomesSync("acme/shop", lambda: client, path=cache)

    sync.sync()

    assert "KeyError" in sync.snapshot()["error"]
    assert cache.exists()  # what was read before the error is saved


def test_a_pr_with_open_findings_is_read_again_even_if_unchanged(tmp_path):
    # The one finding is open; resolving its thread by hand may not move `updated_at`.
    client = _client([_pr(1, NOW.isoformat())])
    sync = OutcomesSync("acme/shop", lambda: client, path=tmp_path / "c")
    sync.sync()
    client.list_review_threads.return_value = [{"comment_id": 11, "is_resolved": True}]

    sync.sync()

    assert client.list_reviews.call_count == 2
    assert sync.snapshot()["prs"][0]["findings"][0]["outcome"] == "dismissed"
