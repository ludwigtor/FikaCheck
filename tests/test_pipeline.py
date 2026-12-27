"""One pull request through the whole pipeline, with only the ends replaced."""

import pytest

from src.ai_reviewer import AIReviewer
from src.demo import DIFF, HEAD, PULL_REQUEST, SLUG, DemoProvider, answer, finding, lookup
from src.diffs import build_file_diff
from src.llm.base import LLMError
from src.llm.scripted import ScriptedBackend
from src.metrics import Metrics
from src.pipeline import ReviewPipeline, StopReviewing
from src.providers.base import ChangesSince
from src.state_manager import StateManager
from src.status_board import StatusBoard, read_status

REPO = {"slug": SLUG}
NEXT = "d" * 40


class Bench:
    def __init__(self, config, *script):
        self.config = config
        self.backend = ScriptedBackend(list(script))
        self.now = 0.0
        self.provider = DemoProvider()
        self.metrics = Metrics()
        self.pipeline = ReviewPipeline(
            config, AIReviewer(config, self.backend), StateManager("data/state.json"), self.metrics,
            StatusBoard(), clock=lambda: self.now,
        )

    def run(self, sha=HEAD, **repo):
        pr = PULL_REQUEST.model_copy(deep=True, update={"source_commit": sha})
        return self.pipeline.process(self.provider, pr, {**REPO, **repo})

    @property
    def entry(self):
        # Read back from disk, as after a restart
        return StateManager("data/state.json").get(SLUG, PULL_REQUEST.id)

    @property
    def asked(self):
        return len(self.backend.conversations)

    @property
    def problems(self):
        return [p["message"] for p in read_status()["problems"]]


@pytest.fixture
def bench(config):
    return lambda *script: Bench(config, *script)


LOOK = lookup("read_file", path="shop/web.py", start_line=1)


def test_a_finding_is_posted_and_the_review_is_recorded(bench):
    b = bench(LOOK, answer(finding()))
    b.run()
    assert [(c["path"], c["line"]) for c in b.provider.inline] == [("shop/orders.py", 8)]
    assert "1 issue found" in b.provider.comments[-1]
    assert (b.entry["status"], b.entry["baseline_sha"], b.entry["comment_count"]) == ("success", HEAD, 1)
    logged = b.metrics.reviews()[0]
    assert logged["findings"] == {"severity:critical": 1, "category:security": 1}
    assert logged["cost_usd"] > 0


def test_a_commit_is_reviewed_once(bench):
    b = bench(answer(), answer())
    b.run()
    assert b.run() is None and b.asked == 1


def test_a_refused_line_becomes_a_normal_comment(bench):
    b = bench(LOOK, answer(finding()))
    b.provider.accept_inline = False
    b.run()
    assert "shop/orders.py:8" in b.provider.comments[0]
    assert b.entry["comment_count"] == 1


def test_a_diff_that_could_not_be_fetched_is_tried_again(bench):
    b = bench(answer())
    b.provider.diff = None
    assert b.run() is None and b.entry is None
    b.provider.diff = DIFF
    assert b.run().status == "success"


@pytest.mark.parametrize("diff", ["", build_file_diff("poetry.lock", "poetry.lock", "@@ -1 +1 @@\n-a\n+b\n")])
def test_nothing_to_review_costs_nothing(bench, diff):
    b = bench()
    b.provider.diff = diff
    b.run()
    assert b.asked == 0 and not b.provider.comments and b.entry["status"] == "skipped"


# -- failures ----------------------------------------------------------------


def test_a_broken_setup_stops_everything_and_is_shown(bench):
    b = bench(LLMError("config", "OpenAI does not offer this model"), answer())
    with pytest.raises(StopReviewing):
        b.run()
    assert b.entry is None and not b.provider.comments
    assert "does not offer this model" in b.problems[0]
    # Fixed: the pull request was not lost, and the warning goes away
    assert b.run().status == "success"
    assert b.problems == []


def test_a_temporary_error_is_tried_three_times(bench):
    b = bench(*[LLMError("transient", "busy")] * 3, answer())
    b.run()
    b.run()
    assert b.entry is None and b.problems == []
    b.run()
    assert b.entry["status"] == "failed" and "busy" in b.problems[0]
    assert b.run() is None and not b.provider.comments


def test_a_failed_review_is_tried_again_with_another_model(bench):
    b = bench(LLMError("permanent", "no"), answer())
    b.run()
    assert b.run() is None
    b.backend.model = "another-model"
    assert b.run().status == "success"


def test_what_a_failed_review_cost_is_counted(bench):
    b = bench(LOOK, LLMError("permanent", "no"))
    b.run()
    assert b.metrics.spent_usd() > 0
    assert b.metrics.reviews()[0]["status"] == "failed"


def test_a_review_that_cannot_be_posted_is_not_paid_for_twice(bench):
    b = bench(LOOK, answer(finding()), answer())
    b.provider.accept_inline = b.provider.accept_comments = False
    b.run()
    assert b.entry["status"] == "failed" and "token may comment" in b.problems[0]
    assert b.run() is None and b.asked == 1


# -- new commits ---------------------------------------------------------------

NEW_COMMIT = build_file_diff("shop/orders.py", "shop/orders.py", "@@ -1 +1,2 @@\n \"\"\"Orders.\"\"\"\n+import os\n")


def test_only_new_commits_are_reviewed_again(bench):
    b = bench(answer(), answer())
    b.run()
    b.provider.changes = ChangesSince("linear", NEW_COMMIT)
    b.run(NEXT)
    request = b.backend.conversations[1].sent[0]
    assert "import os" in request and "customer" not in request
    assert "already been reviewed" in request
    assert f"changes since {HEAD[:7]}" in b.provider.comments[-1]


def test_other_peoples_work_in_a_merge_is_left_out(bench):
    b = bench(answer(), answer())
    b.run()
    merged = NEW_COMMIT + build_file_diff("unrelated.py", "unrelated.py", "@@ -0,0 +1 @@\n+x\n")
    b.provider.changes = ChangesSince("merged", merged)
    b.run(NEXT)
    request = b.backend.conversations[1].sent[0]
    assert "unrelated" not in request and "import os" not in request
    assert "find_orders(customer, status)" in request and "README.md" not in request


def test_a_rebase_means_a_full_review(bench):
    b = bench(answer(), answer())
    b.run()
    b.run(NEXT)
    assert "README.md" in b.backend.conversations[1].sent[0]


def test_commits_after_a_failed_review_cover_what_it_missed(bench):
    b = bench(answer(), LLMError("permanent", "no"), answer())
    b.run()
    b.run(NEXT)
    assert b.entry["baseline_sha"] == HEAD
    asked = []
    b.provider.get_changes_since = lambda slug, base, head: asked.append(base) or ChangesSince("unknown")
    b.run("e" * 40)
    assert asked == [HEAD]


# -- approval ------------------------------------------------------------------


def test_approves_a_clean_review_only_when_asked_to(bench):
    b = bench(answer(), answer())
    b.run()
    assert not b.provider.approved
    b.run(NEXT, auto_approve=True)
    assert b.provider.approved == [7]


def test_a_clean_follow_up_does_not_approve_an_open_critical_finding(bench):
    b = bench(LOOK, answer(finding()), answer(), answer())
    b.run(auto_approve=True)
    b.provider.changes = ChangesSince("linear", NEW_COMMIT)
    b.run(NEXT, auto_approve=True)
    assert not b.provider.approved
    # A full review that comes out clean settles it
    b.provider.changes = ChangesSince("unknown")
    b.run("e" * 40, auto_approve=True)
    assert b.provider.approved == [7]


# -- limits --------------------------------------------------------------------


@pytest.mark.parametrize("limit", ["monthly_usd", "daily_usd", "max_reviews_per_hour"])
def test_limits_hold_reviews_back_without_losing_them(bench, limit):
    b = bench(answer(), answer())
    b.run()
    b.config["budget"][limit] = 0
    with pytest.raises(StopReviewing):
        b.run(NEXT)
    assert b.asked == 1 and b.entry["head_sha"] == HEAD
    assert "Reviews continue" in b.problems[0]
    b.config["budget"][limit] = None
    b.run(NEXT)
    assert b.entry["head_sha"] == NEXT and b.problems == []


def test_waits_until_pushes_have_settled(bench):
    b = bench(answer())
    b.config["polling"]["settle_minutes"] = 5
    assert b.run() is None
    b.now = 200
    assert b.run(NEXT) is None  # a new push starts the wait over
    b.now = 400
    assert b.run(NEXT) is None
    b.now = 501
    assert b.run(NEXT).status == "success"
