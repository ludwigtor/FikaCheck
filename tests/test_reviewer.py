import json

import pytest

from src.ai_reviewer import AIReviewer
from src.demo import DIFF, PULL_REQUEST, SLUG, DemoProvider, answer, finding, lookup
from src.diffs import estimate_tokens, parse_diff, render
from src.llm.base import LLMError, ToolCall, Turn, Usage
from src.llm.scripted import ScriptedBackend
from src.prompts import ANSWER_NOW, CHECK_FIRST, DEFAULT_PROMPT


@pytest.fixture
def review(config):
    def run(*script, provider=None, repo=None, diff=DIFF, **kwargs):
        backend = ScriptedBackend(list(script))
        reviewer = AIReviewer(config, backend)
        result = reviewer.review(
            PULL_REQUEST, parse_diff(diff), {"slug": SLUG, **(repo or {})}, provider or DemoProvider(), **kwargs
        )
        return result, (backend.conversations or [None])[0]
    return run


def test_looks_things_up_then_answers(review):
    result, talk = review(lookup("read_file", path="shop/web.py", start_line=1), answer(finding()))
    assert result.status == "success" and len(result.issues) == 1
    assert talk.tool_modes == ["required", "auto"]
    assert "request.args" in talk.results[0].content
    assert result.lookups == 1
    assert result.cost_usd == pytest.approx(0.0156)


def test_findings_made_without_looking_are_sent_back_once(review):
    result, talk = review(answer(finding()), answer(finding()))
    assert talk.sent[1:] == [CHECK_FIRST]
    assert len(result.issues) == 1


def test_a_clean_answer_is_not_questioned(review):
    result, talk = review(answer())
    assert result.status == "success" and len(talk.sent) == 1


def test_has_to_answer_when_the_steps_run_out(review, config):
    config["ai"]["max_steps"] = 3
    result, talk = review(
        lookup("list_directory", path=""), lookup("list_directory", path="shop"), answer(finding())
    )
    assert talk.tool_modes == ["required", "auto", "none"]
    assert talk.sent[-1] == ANSWER_NOW
    assert result.status == "success"


def test_has_to_answer_when_the_cost_limit_is_near(review, config):
    config["budget"]["per_review_usd"] = 0.01
    _, talk = review(lookup("list_directory", path=""), answer())
    assert talk.tool_modes == ["required", "none"]


@pytest.mark.parametrize("step, kind", [
    (LLMError("config", "bad key"), "config"),
    (LLMError("transient", "busy"), "transient"),
    (Turn(stop="refused"), "permanent"),
    (Turn(stop="length"), "permanent"),
    (Turn(stop="done", text="I think it looks fine"), "transient"),
])
def test_failures_say_what_kind_they_are(review, step, kind):
    result, _ = review(step)
    assert (result.status, result.error_kind) == ("failed", kind)
    assert not result.should_approve


def test_a_failed_review_still_reports_what_it_cost(review):
    result, _ = review(lookup("list_directory", path=""), LLMError("transient", "busy"))
    assert result.cost_usd > 0 and result.input_tokens == 4100


def test_a_malformed_answer_gets_a_second_chance(review):
    assert review(Turn(stop="bad_schema"), answer())[0].status == "success"
    assert review(Turn(stop="bad_schema"), Turn(stop="bad_schema"))[0].error_kind == "transient"


def test_repo_prompt_comes_first_and_the_rules_after(review):
    _, talk = review(answer(), repo={"custom_prompt": "You know Django."})
    assert talk.system.startswith("You know Django.")
    assert "take precedence" in talk.system and DEFAULT_PROMPT not in talk.system


def test_no_model_call_when_nothing_fits(review, config):
    config["review"]["max_prompt_tokens"] = 1
    result, talk = review()
    assert talk is None and len(result.left_out) == 2 and not result.should_approve


def test_a_partial_review_never_approves(review, config):
    config["review"]["max_prompt_tokens"] = estimate_tokens(render(parse_diff(DIFF)[0]))
    result, _ = review(answer())
    assert result.left_out and not result.issues and not result.should_approve


# -- the tools -------------------------------------------------------------


def run_tools(review, *calls, provider=None):
    turn = Turn(stop="tools", tool_calls=[ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], usage=Usage())
    _, talk = review(turn, answer(), provider=provider)
    return [json.loads(r.content) for r in talk.results], talk.results


@pytest.mark.parametrize("path", ["../other/secrets.py", "a/../../b", "..\\x", "a\nb"])
def test_paths_cannot_leave_the_repository(review, path):
    (body,), (raw,) = run_tools(review, ("read_file", {"path": path, "start_line": 1}))
    assert raw.is_error and "inside the repository" in body["error"]


def test_text_search_finds_lines_in_the_pull_requests_own_revision(review):
    provider = DemoProvider()
    bodies, _ = run_tools(
        review, ("search_text", {"text": "FIND_ORDERS("}), ("search_text", {"text": "nothing like this"}),
        provider=provider,
    )
    assert bodies[0]["total_matches"] == 2
    assert any(hit.startswith("shop/web.py:12") for hit in bodies[0]["matches"])
    assert bodies[1]["total_matches"] == 0 and bodies[1]["files_searched"] == 4
    assert provider.archive_downloads == 1


def test_long_files_come_in_parts(review):
    provider = DemoProvider(files={"big.py": "\n".join(f"x = {i}" for i in range(1200))})
    bodies, _ = run_tools(
        review, ("read_file", {"path": "big.py", "start_line": 1}),
        ("read_file", {"path": "big.py", "start_line": 1101}), provider=provider,
    )
    assert bodies[0]["continues_at_line"] == 501 and bodies[0]["total_lines"] == 1200
    assert bodies[1]["content"].splitlines()[-1].strip() == "1200 x = 1199"


def test_the_same_lookup_is_not_repeated_in_full(review):
    call = ("read_file", {"path": "shop/db.py", "start_line": 1})
    bodies, _ = run_tools(review, call, call)
    assert "sqlite3" in bodies[0]["content"] and "Same lookup" in bodies[1]["note"]


def test_bad_calls_get_an_explanation(review):
    bodies, raw = run_tools(
        review, ("read_file", {"start_line": 1}), ("delete_file", {}), ("read_file", {"path": "no.py", "start_line": 1})
    )
    assert "path is missing" in bodies[0]["error"]
    assert "no tool called delete_file" in bodies[1]["error"]
    assert "File not found" in bodies[2]["error"]
    assert all(r.is_error for r in raw)
