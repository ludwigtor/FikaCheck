import json

import pytest

from src.comments import inline_comment, summary_comment
from src.demo import DIFF, PULL_REQUEST, finding
from src.diffs import parse_diff
from src.findings import UnreadableAnswer, parse_answer, select_findings
from src.models import CodeIssue, ReviewResult

FILES = parse_diff(DIFF)


def test_a_well_founded_finding_is_kept():
    kept, dropped = select_findings([finding()], FILES)
    assert len(kept) == 1 and not dropped


@pytest.mark.parametrize("change, reason", [
    ({"confidence": 0.5}, "confidence"),
    ({"evidence": "  "}, "no evidence"),
    ({"severity": "info"}, "below the warning level"),
    ({"severity": "blocker"}, "unknown severity"),
    ({"file_path": "shop/web.py"}, "file is not part"),
    ({"line_number": 400}, "line is not part"),
    ({"title": None}, "unreadable"),
])
def test_weak_findings_are_dropped_with_a_reason(change, reason):
    kept, dropped = select_findings([finding(**change)], FILES)
    assert not kept
    assert reason in dropped[0]


def test_the_same_finding_twice_is_kept_once():
    assert len(select_findings([finding(), finding()], FILES)[0]) == 1


def test_most_severe_first():
    kept, _ = select_findings([finding(severity="warning", title="b"), finding()], FILES)
    assert [i.severity for i in kept] == ["critical", "warning"]


def test_a_finding_about_the_whole_file_has_no_line():
    assert select_findings([finding(line_number=0)], FILES)[0][0].line_number is None


def test_suggestions_can_be_turned_on():
    assert select_findings([finding(severity="info")], FILES, min_severity="info")[0]


@pytest.mark.parametrize("text", ["", "Looks good!", "[]", '{"result": []}', '{"issues": "none"}'])
def test_an_unreadable_answer_is_an_error_not_a_clean_review(text):
    with pytest.raises(UnreadableAnswer):
        parse_answer(text)


def test_answers_in_a_code_block_are_read():
    assert parse_answer("```json\n" + json.dumps({"issues": [1]}) + "\n```") == [1]


# -- how findings look on the pull request ---------------------------------


def test_nobody_is_notified_by_an_annotation():
    text = inline_comment(CodeIssue(**finding(description="@Override is missing, see `@Test`")))
    assert "@Override" not in text and "`@Test`" in text


def test_code_containing_a_fence_stays_in_its_block():
    text = inline_comment(CodeIssue(**finding(suggestion="```\nx\n```")))
    assert "````python\n```\nx\n```\n````" in text


def test_summary_names_what_was_not_reviewed():
    result = ReviewResult(files_changed=1, lines_changed=3, left_out=[("huge.py", "too large")])
    text = summary_comment(result, PULL_REQUEST, "changes since abc1234")
    assert "Not reviewed: 1 file" in text and "huge.py" in text and "changes since abc1234" in text


def test_summary_never_says_looks_good_when_nothing_was_reviewed():
    text = summary_comment(ReviewResult(left_out=[("huge.py", "too large")]), PULL_REQUEST)
    assert "Looks good" not in text and "Not reviewed" in text


def test_findings_without_a_line_are_explained_in_the_summary():
    issue = CodeIssue(**finding(line_number=None, description="Whole file problem."))
    text = summary_comment(ReviewResult(issues=[issue], files_changed=1), PULL_REQUEST)
    assert "Whole file problem." in text
