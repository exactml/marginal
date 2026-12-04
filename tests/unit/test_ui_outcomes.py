import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from marginal.github.errors import GitHubAPIError
from marginal.review.dedup import fingerprint_marker
from marginal.review.render import REVIEW_HEADING
from marginal.ui.outcomes import OutcomesSync, Throttle, Throttled, pr_record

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


def test_an_unreviewed_pr_keeps_its_number_title_and_link():
    record = pr_record(_client([], reviewed=()), _pr(3, NOW.isoformat()), lambda _: True)
    assert record["reviewed"] is False and record["title"] == "PR 3" and record["findings"] == []


def test_a_sync_reads_only_prs_updated_since_the_last_one_and_survives_a_restart(tmp_path):
    recent = NOW.isoformat()
    prs = [_pr(1, recent), _pr(2, recent), _pr(3, recent)]
    client = _client(prs)
    cache = tmp_path / "cache.json"

    first = OutcomesSync("acme/shop", lambda: client, path=cache)
    first.sync()
    snapshot = first.snapshot()["prs"]
    assert [p["number"] for p in snapshot if p["reviewed"]] == [2, 1]
    assert {p["repo"] for p in snapshot} == {"acme/shop"}
    assert client.list_reviews.call_count == 3

    # A restart reads the cache; only the PR updated since is read again.
    prs[1] = _pr(2, (NOW + timedelta(minutes=5)).isoformat())
    second = OutcomesSync("acme/shop", lambda: client, path=cache)
    assert len(second.snapshot()["prs"]) == 3 and not second.never_synced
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


def test_a_pr_record_carries_its_cost(tmp_path):
    client = _client([])
    usage = '{"models": {"anthropic:claude-opus-5-5:-": {"calls": 2, "usd": 0.5}}}'
    client.list_reviews.side_effect = lambda n: [
        {"body": f"{REVIEW_HEADING}\n\nok\n<!-- marginal:usage:{usage} -->", "user": _BOT}
    ]
    record = pr_record(client, _pr(1, NOW.isoformat()), lambda _: True)
    assert record["cost_usd"] == 0.5 and "anthropic:claude-opus-5-5:-" in record["usage"]


def test_a_lookup_reads_an_old_pr_once_then_serves_it_from_the_cache(tmp_path):
    old = _pr(9, (NOW - timedelta(days=200)).isoformat())
    client = _client([], reviewed=(9,))
    client.get_pull_request.return_value = old
    sync = OutcomesSync("acme/shop", lambda: client, path=tmp_path / "c")

    assert sync.lookup(9)["number"] == 9
    assert sync.lookup(9)["number"] == 9
    assert client.get_pull_request.call_count == 1
    assert sync.snapshot()["prs"] == []  # still outside the window's list


def test_a_lookup_of_a_pr_marginal_never_reviewed_finds_it_unreviewed(tmp_path):
    client = _client([], reviewed=())
    client.get_pull_request.return_value = _pr(4, NOW.isoformat())
    record = OutcomesSync("acme/shop", lambda: client, path=tmp_path / "c").lookup(4)
    assert record["reviewed"] is False and record["repo"] == "acme/shop"


def test_the_throttle_spaces_calls_and_caps_them_per_minute():
    now = [0.0]
    throttle = Throttle(per_minute=3, min_gap=1.0, clock=lambda: now[0])
    throttle.take()
    try:
        throttle.take()
        raise AssertionError("a second call within the gap must wait")
    except Throttled as exc:
        assert 0 < exc.retry_after <= 1.0
    for t in (1.5, 3.0):
        now[0] = t
        throttle.take()
    now[0] = 5.0
    try:
        throttle.take()
        raise AssertionError("a fourth call within a minute must wait")
    except Throttled as exc:
        assert exc.retry_after == 55.0
    now[0] = 61.0
    throttle.take()  # the first call has left the window


def test_a_snapshot_right_after_start_already_says_a_sync_is_on(tmp_path, monkeypatch):
    sync = OutcomesSync("acme/shop", lambda: _client([]), path=tmp_path / "c")
    started = threading.Event()
    monkeypatch.setattr(sync, "sync", started.wait)  # the thread hasn't run yet

    sync.start()

    assert sync.snapshot()["syncing"] == {"done": 0, "total": None}
    started.set()


def test_repos_can_share_one_lookup_throttle(tmp_path):
    now = [0.0]
    shared = Throttle(per_minute=1, min_gap=0, clock=lambda: now[0])
    client = _client([], reviewed=(5,))
    client.get_pull_request.return_value = _pr(5, NOW.isoformat())
    a = OutcomesSync("acme/a", lambda: client, path=tmp_path / "a", throttle=shared)
    b = OutcomesSync("acme/b", lambda: client, path=tmp_path / "b", throttle=shared)

    a.lookup(5)
    try:
        b.lookup(5)
        raise AssertionError("the second repo's lookup must count against the same budget")
    except Throttled:
        pass
