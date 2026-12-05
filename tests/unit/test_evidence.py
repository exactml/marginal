import pytest

from marginal.review import Evidence, Finding, Severity
from marginal.review.evidence import CodeView, check, decide, on_reviewed_code

# The diff shows lines 10-12 of the new pk.py.
PATCH = (
    "@@ -10,2 +10,3 @@\n"
    " def _is_pk_set(self, meta=None):\n"
    "-    return pk is not None\n"
    "+    value = self._get_pk_val(meta)\n"
    "+    return not (value is None or isinstance(value, DatabaseDefault))\n"
)
FILES = [{"filename": "pk.py", "patch": PATCH}]


def _view(tmp_path, files=FILES, context=""):
    return CodeView(str(tmp_path), files, context)


def _finding(evidence, trigger="saving through `_is_pk_set`", severity=Severity.HIGH):
    return Finding(
        file="pk.py",
        line=12,
        severity=severity,
        message="A DatabaseDefault pk now reads as unset.",
        trigger=trigger,
        evidence=[Evidence(file=f, line=n, quote=q) for f, n, q in evidence],
    )


QUOTE = "return not (value is None or isinstance(value, DatabaseDefault))"


def test_a_quote_is_found_at_its_line_in_the_diff(tmp_path):
    assert _view(tmp_path).has_quote("pk.py", 12, QUOTE)


@pytest.mark.parametrize("line", [10, 14])
def test_a_quote_two_lines_off_is_still_found(tmp_path, line):
    assert _view(tmp_path).has_quote("pk.py", line, QUOTE)


def test_a_quote_three_lines_off_is_not_found(tmp_path):
    assert not _view(tmp_path).has_quote("pk.py", 15, QUOTE)


def test_a_quote_ignores_surrounding_whitespace_and_may_be_part_of_the_line(tmp_path):
    view = _view(tmp_path)

    assert view.has_quote(
        "pk.py", 12, "   return not (value is None  or isinstance(value, DatabaseDefault))"
    )
    assert view.has_quote("pk.py", 12, "isinstance(value, DatabaseDefault)")
    # Too short to prove anything on its own.
    assert not view.has_quote("pk.py", 12, "value")


def test_invented_code_is_not_found(tmp_path):
    assert not _view(tmp_path).has_quote("pk.py", 12, "return self.pk_is_set_cache[meta]")


def test_a_line_the_diff_doesnt_show_is_read_from_the_checkout(tmp_path):
    (tmp_path / "base.py").write_text("\n" * 96 + "        if not self._is_pk_set(meta):\n")

    assert _view(tmp_path).has_quote("base.py", 97, "if not self._is_pk_set(meta):")


def test_a_quote_never_reads_outside_the_checkout(tmp_path):
    outside = tmp_path.parent / "secret.py"
    outside.write_text("token = 'x'\n")
    repo = tmp_path / "repo"
    repo.mkdir()

    assert not CodeView(str(repo), []).has_quote("../secret.py", 1, "token = 'x'")


def test_a_trigger_is_concrete_when_it_names_code_the_model_was_shown(tmp_path):
    view = _view(tmp_path, context="`Model._save_table` is called from: base.py:1097")

    assert view.names_code("`Model.save()` reaches `_save_table()`", [])
    assert view.names_code("calling _get_pk_val with a db default", [])
    assert not view.names_code("whenever someone saves something", [])
    assert not view.names_code("calling `frobnicate_widget()`", [])


def test_a_trigger_may_name_code_from_a_verified_quote(tmp_path):
    assert _view(tmp_path, files=[]).names_code(
        "via `get_pk_value_on_save`", ["pk_val = meta.pk.get_pk_value_on_save(self)"]
    )


def test_check_counts_verified_quotes_and_whether_a_caller_was_shown(tmp_path):
    (tmp_path / "base.py").write_text("\n" * 96 + "        if not self._is_pk_set(meta):\n")
    finding = _finding(
        [
            ("pk.py", 12, QUOTE),
            ("base.py", 97, "if not self._is_pk_set(meta):"),
            ("pk.py", 12, "nope()"),
        ]
    )

    checks = check(finding, _view(tmp_path))

    assert checks.quotes == (True, True, False)
    assert (checks.quotes_verified, checks.quotes_not_found) == (2, 1)
    assert checks.trigger_concrete
    # base.py:97 is outside the diff: the model quoted a caller.
    assert checks.caller_shown


def test_only_the_first_three_quotes_count(tmp_path):
    finding = _finding([("pk.py", 12, "nope()")] * 3 + [("pk.py", 12, QUOTE)])

    assert check(finding, _view(tmp_path)).quotes == (False, False, False)


@pytest.mark.parametrize(
    ("evidence", "trigger", "reason"),
    [
        ([], "saving through `_is_pk_set`", "no quoted evidence"),
        (
            [("pk.py", 12, "return self.cache[meta]")],
            "saving through `_is_pk_set`",
            "quoted line not found",
        ),
        ([("pk.py", 12, QUOTE)], "whenever someone saves", "no concrete trigger"),
    ],
)
def test_decide_drops_a_finding_and_says_why(tmp_path, evidence, trigger, reason):
    [decision] = decide([_finding(evidence, trigger)], _view(tmp_path), max_comments=8)

    assert not decision.posted
    assert decision.reason == reason


def test_decide_posts_a_finding_with_a_verified_quote_and_a_concrete_trigger(tmp_path):
    finding = _finding([("pk.py", 12, QUOTE)])

    [decision] = decide([finding], _view(tmp_path), max_comments=8)

    assert decision.posted
    assert decision.reason == "1 verified quote, concrete trigger"
    assert finding.checks.quotes == (True,)


def test_decide_ranks_by_severity_then_verified_quotes_and_caps(tmp_path):
    low = _finding([("pk.py", 12, QUOTE)], severity=Severity.LOW)
    high_one = _finding([("pk.py", 12, QUOTE)], severity=Severity.HIGH)
    high_two = _finding([("pk.py", 12, QUOTE), ("pk.py", 11, "value = self._get_pk_val(meta)")])
    dropped = _finding([], severity=Severity.CRITICAL)

    decisions = decide([low, high_one, dropped, high_two], _view(tmp_path), max_comments=2)

    assert [(d.finding, d.posted) for d in decisions] == [
        (high_two, True),
        (high_one, True),
        (dropped, False),
        (low, False),
    ]
    assert decisions[-1].reason == "over review.max_comments"


def test_a_pre_existing_finding_on_unchanged_lines_stays_pre_existing(tmp_path):
    finding = _finding([("pk.py", 10, "def _is_pk_set(self, meta=None):")])
    finding.pre_existing = True

    [decision] = decide([finding], _view(tmp_path), max_comments=8)

    assert decision.posted
    assert finding.pre_existing


def test_a_finding_quoting_an_added_line_is_never_pre_existing(tmp_path):
    finding = _finding([("pk.py", 10, "def _is_pk_set(self, meta=None):"), ("pk.py", 12, QUOTE)])
    finding.pre_existing = True

    decide([finding], _view(tmp_path), max_comments=8)

    assert not finding.pre_existing


def test_pre_existing_findings_rank_after_the_prs_own_and_are_cut_first(tmp_path):
    old = _finding([("pk.py", 10, "def _is_pk_set(self, meta=None):")], severity=Severity.CRITICAL)
    old.pre_existing = True
    new = _finding([("pk.py", 12, QUOTE)], severity=Severity.LOW)

    decisions = decide([old, new], _view(tmp_path), max_comments=1)

    assert [(d.finding, d.posted) for d in decisions] == [(new, True), (old, False)]


def test_a_finding_numbered_a_line_off_moves_to_its_quote(tmp_path):
    finding = _finding([("pk.py", 11, QUOTE)])
    finding.line = 11

    decide([finding], _view(tmp_path), max_comments=5)

    assert (finding.line, finding.evidence[0].line) == (12, 12)
    assert finding.checks.quotes == (True,)


def test_a_finding_on_another_line_keeps_it_while_its_quote_moves(tmp_path):
    finding = _finding([("pk.py", 11, QUOTE)])
    finding.line = 10

    decide([finding], _view(tmp_path), max_comments=5)

    assert (finding.line, finding.evidence[0].line) == (10, 12)


def test_locate_prefers_the_nearest_matching_line(tmp_path):
    (tmp_path / "dup.py").write_text("x = 1\ny = 2\nx = 1\n")
    assert _view(tmp_path, files=[]).locate("dup.py", 2, "x = 1") in (1, 3)
    assert _view(tmp_path, files=[]).locate("dup.py", 3, "x = 1") == 3
    assert _view(tmp_path, files=[]).locate("dup.py", 2, "z = 9") is None


def test_a_finding_already_on_a_quote_stays_when_another_quote_moves(tmp_path):
    finding = _finding([("pk.py", 12, QUOTE), ("pk.py", 12, "value = self._get_pk_val(meta)")])

    decide([finding], _view(tmp_path), max_comments=5)

    assert finding.line == 12
    assert [e.line for e in finding.evidence] == [12, 11]


def test_a_finding_on_a_diff_line_isnt_moved_out_of_the_diff(tmp_path):
    (tmp_path / "pk.py").write_text("\n" * 12 + "x = 1\nnot_in_diff = True\n")
    finding = _finding([("pk.py", 12, "not_in_diff = True")])

    decide([finding], _view(tmp_path), max_comments=5)

    assert finding.line == 12  # stays inline, and so does its quote
    assert finding.evidence[0].line == 12
    assert finding.checks.caller_shown is False  # a numbering slip isn't a caller


def test_a_finding_with_no_line_takes_its_quote_in_the_diff(tmp_path):
    finding = _finding([("other.py", 3, "x = 1"), ("pk.py", 11, QUOTE)])
    finding.line = None

    decide([finding], _view(tmp_path), max_comments=5)

    assert finding.line == 12


def test_a_finding_with_no_line_stays_unanchored_without_a_quote_in_the_diff(tmp_path):
    (tmp_path / "pk.py").write_text("\n" * 13 + "not_in_diff = True\n")
    finding = _finding([("pk.py", 14, "not_in_diff = True")])
    finding.line = None

    decide([finding], _view(tmp_path), max_comments=5)

    assert finding.line is None


def _checked(finding, tmp_path):
    decide([finding], _view(tmp_path), max_comments=8)
    return finding


# Since the last review, the push changed only line 11.
CHANGED = [{"filename": "pk.py", "patch": "@@ -10,2 +10,2 @@\n x\n-y\n+    value = 1\n"}]


def test_on_reviewed_code_picks_minor_findings_on_code_the_push_didnt_change(tmp_path):
    serious = _checked(_finding([("pk.py", 12, QUOTE)], severity=Severity.HIGH), tmp_path)
    on_change = _checked(
        _finding([("pk.py", 11, "value = self._get_pk_val(meta)")], severity=Severity.LOW),
        tmp_path,
    )
    minor_old = _checked(_finding([("pk.py", 12, QUOTE)], severity=Severity.MEDIUM), tmp_path)
    unverified_on_change = _checked(
        _finding([("pk.py", 11, "nope()"), ("pk.py", 12, QUOTE)], severity=Severity.LOW), tmp_path
    )

    picked = on_reviewed_code(
        [serious, on_change, minor_old, unverified_on_change], CHANGED, Severity.HIGH
    )

    assert picked == [minor_old, unverified_on_change]


def test_a_changed_file_without_a_patch_counts_as_changed_throughout(tmp_path):
    finding = _checked(_finding([("pk.py", 12, QUOTE)], severity=Severity.LOW), tmp_path)

    assert on_reviewed_code([finding], [{"filename": "pk.py"}], Severity.HIGH) == []


def test_a_finding_next_to_a_deleted_line_counts_as_changed(tmp_path):
    finding = _checked(_finding([("pk.py", 12, QUOTE)], severity=Severity.LOW), tmp_path)
    # The push deleted a guard just above line 12: the hunk spans 11-12 on the new side.
    deleted_guard = [{"filename": "pk.py", "patch": "@@ -11,3 +11,2 @@\n a\n-guard()\n b\n"}]

    assert on_reviewed_code([finding], deleted_guard, Severity.HIGH) == []


def test_a_finding_on_a_changed_line_isnt_tagged_whatever_it_quotes(tmp_path):
    finding = _checked(_finding([("pk.py", 12, QUOTE)], severity=Severity.LOW), tmp_path)
    finding.line = 11  # inside the push's hunk; its quote is on line 12, outside it

    assert on_reviewed_code([finding], CHANGED, Severity.HIGH) == []
