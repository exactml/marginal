"""Tests of the benchmark scorer with hand-made findings: no network, no model."""

import json

import pytest
from pydantic import ValidationError
from score import (
    HERE,
    Case,
    _case_cell,
    load_suite,
    main,
    markdown,
    review_cost,
    run_metrics,
    score,
    score_review,
)

# $4 / $20 per million input / output tokens.
MODEL = "anthropic:claude-opus-5-5"
ATTEMPT = {"tool": "marginal", "provider": "anthropic", "model": "claude-opus-5-5"}
ATTEMPT_ID = "marginal/anthropic/claude-opus-5-5"


def bug_case(**overrides) -> Case:
    fields = {
        "id": "unchecked-path",
        "upstream": "owner/repo",
        "base": "a" * 40,
        "head": "b" * 40,
        "kind": "security",
        "merged": "2026-07-01",
        "source": "https://github.com/owner/repo/pull/1",
        "must_find": [{"file": "app.py", "lines": [10, 20], "severity": "high"}],
        "must_not_flag": [{"file": "app.py", "lines": [1, 5]}],
    }
    return Case.model_validate(fields | overrides)


def clean_case() -> Case:
    return bug_case(id="clean-refactor", kind="clean", must_find=[], must_not_flag=[])


def finding(file="app.py", line=12, severity="high", message="bug") -> dict:
    return {"file": file, "line": line, "severity": severity, "message": message}


def review(*findings, seconds=10.0, usage=None) -> dict:
    return {"findings": list(findings), "seconds": seconds, "usage": usage}


def test_classifies_hit_duplicate_false_positive_and_unlabeled():
    result = score_review(
        bug_case(),
        review(
            finding(line=12),
            finding(line=15, message="same bug again"),
            finding(line=3),
            finding(line=40),
            finding(file="other.py", line=12),
            finding(line=None),
        ),
    )

    assert result["hits"] == 1
    assert result["duplicates"] == 1
    assert result["false_positives"] == 1
    assert [(f["file"], f["line"]) for f in result["unlabeled"]] == [
        ("app.py", 40),
        ("other.py", 12),
        ("app.py", None),
    ]
    assert result["correct"]


def test_recall_before_rules_counts_findings_the_rules_dropped():
    dropped = review() | {"dropped_findings": [finding(line=12, severity="low")]}

    result = score_review(bug_case(), dropped)

    assert result["hits"] == 0
    assert result["hits_before_rules"] == 1
    assert not result["correct"]  # only posted findings count as a catch
    assert score_review(bug_case(), review(finding(line=12)))["hits_before_rules"] == 1
    assert score_review(bug_case(), review())["hits_before_rules"] == 0


def test_a_finding_with_a_line_range_hits_when_the_range_overlaps():
    # The answer key is app.py lines 10-20.
    assert score_review(bug_case(), review(finding(line=5) | {"end_line": 12}))["hits"] == 1
    assert score_review(bug_case(), review(finding(line=21) | {"end_line": 30}))["hits"] == 0


def test_a_finding_with_a_start_line_hits_from_where_it_starts():
    # marginal keeps `line` as its anchor and reports the span's first line apart.
    spanning = finding(line=22) | {"start_line": 18, "end_line": 22}

    assert score_review(bug_case(), review(spanning))["hits"] == 1
    assert score_review(bug_case(), review(finding(line=22)))["hits"] == 0


def test_evidence_accuracy_counts_hits_whose_verified_quote_is_on_the_bug():
    def quoted(line, verified=True):
        return finding() | {"evidence": [{"file": "app.py", "line": line, "verified": verified}]}

    on_key = score_review(bug_case(), review(quoted(15)))
    elsewhere = score_review(bug_case(), review(quoted(40)))
    unverified = score_review(bug_case(), review(quoted(15, verified=False)))
    no_quotes = score_review(bug_case(), review(finding()))

    assert (on_key["evidenced"], on_key["evidence_on_key"]) == (1, 1)
    assert (elsewhere["evidenced"], elsewhere["evidence_on_key"]) == (1, 0)
    assert (unverified["evidenced"], unverified["evidence_on_key"]) == (1, 0)
    # A tool that quotes nothing (PR-Agent) is left out, not scored 0.
    assert (no_quotes["evidenced"], no_quotes["evidence_on_key"]) == (0, 0)


def test_a_hit_without_severity_is_left_out_of_severity_accuracy():
    result = score_review(bug_case(), review(finding(severity=None)))

    assert result["hits"] == 1
    assert result["rated"] == 0
    assert result["severe_enough"] == 0


def test_bug_case_without_a_hit_is_wrong():
    assert not score_review(bug_case(), review(finding(line=40)))["correct"]


def test_any_finding_on_a_clean_case_is_a_false_positive():
    result = score_review(clean_case(), review(finding(line=None), finding(line=3)))

    assert result["false_positives"] == 2
    assert result["unlabeled"] == []
    assert not result["correct"]
    assert score_review(clean_case(), review())["correct"]


def test_severity_below_expected_is_counted():
    assert score_review(bug_case(), review(finding(severity="critical")))["severe_enough"] == 1
    assert score_review(bug_case(), review(finding(severity="medium")))["severe_enough"] == 0


def test_cost_is_never_guessed():
    usage = {"model": MODEL, "input_tokens": 1_000_000, "output_tokens": 100_000}

    assert review_cost(usage) == pytest.approx(6.0)
    assert review_cost(usage | {"model": "anthropic:claude-unknown"}) is None
    assert review_cost(usage | {"output_tokens": None}) is None
    assert review_cost(None) is None


def write_raw(raw, case_id, run, data, attempt_id=ATTEMPT_ID):
    (raw / attempt_id / case_id).mkdir(parents=True, exist_ok=True)
    (raw / attempt_id / case_id / f"{run}.json").write_text(json.dumps(data))


@pytest.fixture
def suite(tmp_path):
    cases = tmp_path / "cases.yml"
    cases.write_text(
        json.dumps(
            {
                "config": "marginal-config.yaml",
                "attempts": [ATTEMPT, ATTEMPT | {"provider": "openai", "model": "gpt-5.5"}],
                "cases": [bug_case().model_dump(mode="json"), clean_case().model_dump(mode="json")],
            }
        )
    )
    return load_suite(cases)


def test_score_reports_median_and_range_across_runs(suite, tmp_path):
    raw = tmp_path / "raw"
    usage = {"model": MODEL, "input_tokens": 1_000_000, "output_tokens": 0}
    write_raw(raw, "unchecked-path", 1, review(finding(), seconds=10, usage=usage))
    write_raw(raw, "clean-refactor", 1, review(seconds=20, usage=usage))
    write_raw(raw, "unchecked-path", 2, review(finding(line=40), seconds=30, usage=usage))
    write_raw(raw, "clean-refactor", 2, review(finding(), seconds=40, usage=usage))
    write_raw(raw, "unchecked-path", 3, review(finding(), seconds=50))
    write_raw(raw, "clean-refactor", 3, review(seconds=60, usage=usage))

    result = score(suite, raw)["attempts"][ATTEMPT_ID]

    assert result["runs"] == 3
    assert result["overall"]["recall"] == {"median": 1.0, "min": 0.0, "max": 1.0}
    assert result["overall"]["accuracy"] == {"median": 1.0, "min": 0.0, "max": 1.0}
    # Run 2 has no hit and one false positive, so precision is 0.
    assert result["overall"]["precision"] == {"median": 1.0, "min": 0.0, "max": 1.0}
    assert result["overall"]["seconds"] == {"median": 35.0, "min": 15.0, "max": 55.0}
    # Run 3 has a review without usage: its cost is unknown, not zero.
    assert result["overall"]["cost_usd"] == {"median": 8.0, "min": 8.0, "max": 8.0}
    assert result["by_kind"]["clean"]["recall"] is None
    assert result["by_case"] == {
        "clean-refactor": {"kind": "clean", "runs": 3, "correct": 2, "raised": 0, "posted": 1},
        "unchecked-path": {"kind": "security", "runs": 3, "correct": 2, "raised": 2, "posted": 3},
    }
    assert result["by_kind"]["clean"]["accuracy"]["min"] == 0.0
    assert result["unlabeled"] == [
        {"case": "unchecked-path", "run": "2"} | finding(line=40),
    ]


def result_with(recall: float, seconds: float, runs: int = 3) -> dict:
    spread = lambda v: {"median": v, "min": v, "max": v}  # noqa: E731
    metrics = {
        "recall": spread(recall),
        "recall_before_rules": spread(recall),
        "evidence_accuracy": None,
        "precision": spread(1.0),
        "accuracy": spread(1.0),
        "severity_accuracy": None,
        "seconds": spread(seconds),
        "cost_usd": None,
        "duplicates": spread(0),
        "unlabeled": spread(0),
    }
    attempt = {"runs": runs, "cases": ["x"], "overall": metrics, "by_kind": {}, "unlabeled": []}
    return {"attempts": {ATTEMPT_ID: attempt}}


def test_markdown_colors_and_explains_each_metric_without_a_baseline():
    text = markdown(result_with(1.0, 10.0), {}, tolerance=0.05)

    assert f"| Metric | `{ATTEMPT_ID}` (3 runs) | What it means |" in text
    assert "| **Recall** | 🟢 1.00 | Known bugs the reviewer posted a finding for |" in text
    assert "| **Severity accuracy** | ⚪ n/a |" in text
    # Time has no good-or-bad line, so no dot.
    assert "| **Time** | 10.0 | Median seconds per review |" in text
    assert "No baseline yet." in text
    assert "| Recall | 1.00 | — | 1.00–1.00 |" in text  # the folded details


def test_markdown_drops_the_range_for_a_single_run():
    text = markdown(result_with(0.4, 10.0, runs=1), {}, tolerance=0.05)

    assert f"`{ATTEMPT_ID}` (1 run)" in text
    assert "Range" not in text
    assert "| **Recall** | 🔴 0.40 |" in text


def test_markdown_warns_only_on_regressions_beyond_tolerance():
    old = result_with(1.0, 10.0)

    text = markdown(result_with(0.5, 20.0), old, tolerance=0.05)
    assert "| **Recall** | 🟡 0.50 ⚠ |" in text
    assert "| **Time** | 20.0 ⚠ |" in text
    assert "| Recall | 0.50 | 1.00 |" in text  # baseline in the folded details

    text = markdown(result_with(0.97, 11.0), old, tolerance=0.05)
    assert " ⚠ |" not in text


def test_markdown_puts_attempts_side_by_side_against_their_own_baselines():
    other = "marginal/openai/gpt-5.5"
    result = result_with(0.5, 10.0)
    result["attempts"][other] = result_with(1.0, 5.0, runs=1)["attempts"][ATTEMPT_ID]
    for attempt_id, outcome in ((ATTEMPT_ID, (0, 2)), (other, (1, 1))):
        correct, raised = outcome
        runs = result["attempts"][attempt_id]["runs"]
        result["attempts"][attempt_id]["by_case"] = {
            "unchecked-path": {
                "kind": "security",
                "runs": runs,
                "correct": correct,
                "raised": raised,
                "posted": correct,
            }
        }

    text = markdown(result, result_with(1.0, 10.0), tolerance=0.05)

    assert f"| Metric | `{ATTEMPT_ID}` (3 runs) | `{other}` (1 run) | What it means |" in text
    # Only the first attempt has a baseline, and it dropped.
    assert "| **Recall** | 🟡 0.50 ⚠ | 🟢 1.00 |" in text
    assert f"| Case | Kind | `{ATTEMPT_ID}` | `{other}` |" in text
    assert "| `unchecked-path` | security | 🟡 raised 2/3, dropped | ✅ caught |" in text


def test_case_cells_say_caught_raised_missed_or_quiet():
    def case(kind="logic", runs=1, correct=0, raised=0, posted=0):
        return {"kind": kind, "runs": runs, "correct": correct, "raised": raised, "posted": posted}

    assert _case_cell(None) == "—"
    assert _case_cell(case(correct=1, raised=1, posted=1)) == "✅ caught"
    assert _case_cell(case(runs=3, correct=1, raised=1)) == "🟡 caught 1/3"
    assert _case_cell(case(raised=1)) == "🟡 raised, dropped"
    assert _case_cell(case()) == "❌ missed"
    assert _case_cell(case(kind="clean", correct=1)) == "✅ quiet"
    assert _case_cell(case(kind="clean", runs=2, correct=1, posted=3)) == (
        "❌ 3 findings, quiet 1/2"
    )


def test_main_writes_score_and_fails_only_on_broken_input(suite, tmp_path, capsys):
    cases = tmp_path / "cases.yml"
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps(result_with(1.0, 1.0)))
    raw = tmp_path / "raw"
    write_raw(raw, "unchecked-path", 1, review(seconds=100))
    out = tmp_path / "score.json"
    args = ["--cases", str(cases), "--raw", str(raw), "--baseline", str(baseline)]

    # A regression still exits 0: the gate is soft.
    assert main([*args, "--out", str(out)]) == 0
    assert "⚠" in capsys.readouterr().out
    assert json.loads(out.read_text())["attempts"][ATTEMPT_ID]["runs"] == 1

    assert main([*args, "--raw", str(tmp_path / "missing"), "--out", str(out)]) == 2


def test_each_attempt_is_scored_on_its_own_and_one_without_results_is_left_out(suite, tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw, "unchecked-path", 1, review(finding()))
    write_raw(raw, "unchecked-path", 1, review(finding(line=40)), "marginal/openai/gpt-5.5")

    attempts = score(suite, raw)["attempts"]

    assert attempts[ATTEMPT_ID]["overall"]["recall"]["median"] == 1.0
    assert attempts["marginal/openai/gpt-5.5"]["overall"]["recall"]["median"] == 0.0

    write_raw(tmp_path / "only-one", "unchecked-path", 1, review(finding()))
    assert list(score(suite, tmp_path / "only-one")["attempts"]) == [ATTEMPT_ID]


def test_answer_key_must_fit_the_kind():
    with pytest.raises(ValidationError):
        bug_case(must_find=[])
    with pytest.raises(ValidationError):
        bug_case(kind="clean")
    with pytest.raises(ValidationError):
        bug_case(must_not_flag=[{"file": "app.py", "lines": [5, 1]}])


def test_shipped_cases_are_valid():
    suite = load_suite(HERE / "cases.yml")

    assert (HERE / suite.config).is_file()
    assert [attempt.id for attempt in suite.attempts] == [
        ATTEMPT_ID,
        "pr-agent/anthropic/claude-opus-5-5",
    ]


# -- reversals and knowledge --------------------------------------------------


def reversal_case(**overrides) -> Case:
    accepted = [
        {
            "kind": "rule",
            "about": "app.py",
            "statement": "Totals round once.",
            "pr": 462,
            "broken": True,
        },
        {"kind": "rule", "about": "app.py", "statement": "Prices are in cents.", "pr": 301},
    ]
    return bug_case(id="rounding-reversal", kind="reversal", accepted=accepted, **overrides)


def test_a_reversal_case_needs_one_broken_claim_with_its_pr():
    unmarked = [{"kind": "rule", "about": "app.py", "statement": "Totals round once.", "pr": 462}]
    with pytest.raises(ValidationError, match="needs one broken accepted claim"):
        bug_case(kind="reversal", accepted=unmarked)


def test_every_claim_on_a_reversal_case_needs_its_pr():
    accepted = [
        {"kind": "rule", "about": "app.py", "statement": "s", "pr": 1, "broken": True},
        {"kind": "rule", "about": "app.py", "statement": "t"},
    ]
    with pytest.raises(ValidationError, match="needs its PR"):
        bug_case(kind="reversal", accepted=accepted)


def test_only_a_reversal_case_breaks_an_accepted_claim():
    broken = [{"kind": "rule", "about": "app.py", "statement": "s", "pr": 1, "broken": True}]
    with pytest.raises(ValidationError, match="only a reversal case"):
        bug_case(accepted=broken)


def test_a_reversal_hit_counts_as_named_only_when_it_names_the_earlier_pr():
    named = score_review(reversal_case(), review(finding(message="Reverses PR #462's rule")))
    unnamed = score_review(reversal_case(), review(finding(message="Rounds twice")))
    # Every claim carries a PR number, so naming an unbroken one isn't a catch.
    decoy = score_review(reversal_case(), review(finding(message="Reverses PR #301's rule")))
    longer = score_review(reversal_case(), review(finding(message="Reverses PR #4621's rule")))

    assert (named["reversal_hits"], named["reversals_named"]) == (1, 1)
    assert (unnamed["reversal_hits"], unnamed["reversals_named"]) == (1, 0)
    assert (decoy["reversal_hits"], decoy["reversals_named"]) == (1, 0)
    assert (longer["reversal_hits"], longer["reversals_named"]) == (1, 0)


def claim(kind="rule", file="app.py", line=30) -> dict:
    return {"kind": kind, "statement": "s", "about": file, "evidence": {"file": file, "line": line}}


def test_knowledge_is_matched_by_kind_and_evidence_line():
    case = bug_case(
        must_propose=[{"kind": "rule", "file": "app.py", "lines": [28, 32], "statement": "s"}]
    )
    reported = [claim(), claim(), claim(kind="decision"), claim(line=99)]

    result = score_review(case, review() | {"knowledge": reported})

    # The second rule on the same lines is a duplicate, not invented; the
    # decision there and the rule elsewhere are invented.
    assert (result["claims_expected"], result["claim_hits"], result["invented_knowledge"]) == (
        1,
        1,
        2,
    )


def test_a_tool_that_reports_no_knowledge_gets_no_knowledge_score():
    """PR-Agent has no knowledge output: n/a, never a zero."""
    result = score_review(bug_case(), review(finding()))

    assert result["claims_expected"] is None
    assert run_metrics([result])["knowledge_recall"] is None
    assert run_metrics([result])["invented_knowledge"] is None


def test_a_finding_on_another_place_of_the_same_bug_is_a_hit():
    case = bug_case(
        must_find=[
            {
                "file": "app.py",
                "lines": [10, 20],
                "severity": "high",
                "also": [{"file": "dev.txt", "lines": [140, 140]}],
            }
        ]
    )
    assert score_review(case, review(finding(file="dev.txt", line=140)))["hits"] == 1


def test_a_valid_extra_finding_is_counted_on_its_own():
    case = bug_case(valid_extra=[{"file": "demo.py", "lines": [30, 35]}])
    result = score_review(case, review(finding(file="demo.py", line=33), finding(line=12)))
    assert (result["hits"], result["valid_extra"], result["false_positives"]) == (1, 1, 0)
    assert result["unlabeled"] == []
    assert run_metrics([result])["valid_extra"] == 1
    assert run_metrics([result])["precision"] == 1.0  # both posts are real


def test_a_clean_case_cant_have_valid_extras():
    with pytest.raises(ValidationError, match="nothing real to find"):
        bug_case(kind="clean", must_find=[], valid_extra=[{"file": "a.py", "lines": [1, 2]}])


def test_repeats_on_a_valid_extra_are_duplicates():
    case = bug_case(valid_extra=[{"file": "demo.py", "lines": [30, 35]}])
    result = score_review(case, review(*[finding(file="demo.py", line=31)] * 3))
    assert (result["valid_extra"], result["duplicates"]) == (1, 2)


def test_a_valid_extra_cant_overlap_the_known_bug():
    with pytest.raises(ValidationError, match="overlaps must_find"):
        bug_case(valid_extra=[{"file": "app.py", "lines": [18, 25]}])


def test_a_valid_extra_cant_overlap_a_known_bugs_other_place():
    key = {
        "file": "app.py",
        "lines": [10, 20],
        "severity": "high",
        "also": [{"file": "dev.txt", "lines": [140, 140]}],
    }
    with pytest.raises(ValidationError, match="overlaps must_find"):
        bug_case(must_find=[key], valid_extra=[{"file": "dev.txt", "lines": [138, 142]}])
