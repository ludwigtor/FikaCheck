"""State, metrics, prices, configuration and ticket keys."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from src.config import ConfigError, ai_settings, check_config, load_config, with_defaults
from src.demo import PULL_REQUEST
from src.llm.base import Usage
from src.metrics import Metrics, minutes_saved, read_jsonl, summarize
from src.models import CodeIssue, ReviewResult
from src.pricing import PRICES, cost_usd
from src.state_manager import StateManager
from src.tickets import extract_ticket_keys

# -- state -------------------------------------------------------------------


def write_state(entry):
    Path("s.json").write_text(json.dumps({"a/b": {"1": {"head_sha": "abc", **entry}}}))
    return StateManager("s.json")


@pytest.mark.parametrize("entry, baseline", [
    ({"status": "success", "bootstrap": False}, "abc"),
    ({"status": "success", "bootstrap": True}, None),
    ({"status": "failed"}, None),
])
def test_history_from_earlier_versions_is_understood(entry, baseline):
    state = write_state(entry)
    assert state.is_handled("a/b", 1, "abc", "openai/x") is (entry["status"] != "failed")
    assert state.baseline("a/b", 1) == baseline


def test_unreadable_history_is_kept_aside():
    Path("s.json").write_text("{broken")
    assert StateManager("s.json").state == {}
    assert Path("s.unreadable.json").read_text() == "{broken"


def test_read_only_state_writes_nothing():
    state = StateManager("s.json", read_only=True)
    state.mark_all_seen("a/b", [PULL_REQUEST])
    assert not Path("s.json").exists()


# -- metrics -------------------------------------------------------------------


def test_damaged_lines_are_skipped():
    Path("x.jsonl").write_text('{"a": 1}\n{"a": \n[]\n{"a": 2}\n')
    assert [e["a"] for e in read_jsonl("x.jsonl")] == [1, 2]


def test_totals():
    issue = CodeIssue(severity="warning", category="bug", title="t", description="d", file_path="f")
    metrics = Metrics()
    metrics.record_review("a/b", PULL_REQUEST, ReviewResult(issues=[issue], lines_changed=200, cost_usd=0.5), 1)
    metrics.record_review("a/b", PULL_REQUEST, ReviewResult(lines_changed=1, cost_usd=0.25), 0)
    metrics.record_review("a/b", PULL_REQUEST, ReviewResult(status="failed", cost_usd=0.25), 0)
    totals = summarize(metrics.reviews(days=1))
    assert (totals["prs_reviewed"], totals["reviews"], totals["failed"]) == (1, 2, 1)
    assert totals["cost_usd"] == 1.0 == metrics.spent_this_month_usd()
    assert totals["hours_saved_estimate"] == 0.5  # 30 + 2 minutes
    assert totals["by_severity"] == {"warning": 1} and totals["by_category"] == {"bug": 1}
    assert metrics.reviews_in_last_hour() == 3


def test_old_entries_count_too():
    Path("metrics").mkdir()
    Path("metrics/reviews_2026-01-05.jsonl").write_text(
        '{"repo": "a/b", "pr_id": 1, "comments": 2, "input_tokens": 1000000, "output_tokens": 100000}\n'
    )
    metrics = Metrics()
    assert metrics.reviews(days=1) == []
    totals = summarize(metrics.reviews())
    assert (totals["issues_found"], totals["cost_usd"], totals["hours_saved_estimate"]) == (2, 0.45, 0.2)


@pytest.mark.parametrize("lines, minutes", [(None, 12), (1, 2), (200, 30), (9000, 60)])
def test_time_saved_follows_the_size_of_the_change(lines, minutes):
    assert minutes_saved({"lines_changed": lines}) == minutes


# -- prices --------------------------------------------------------------------


@pytest.mark.parametrize("model, usage, expected", [
    ("gpt-6.2-sol", Usage(input=1_000_000 // 4, output=0), 0.5),
    ("gpt-6.2-sol", Usage(input=300_000, output=10_000), 300_000 * 4e-6 + 10_000 * 15e-6),
    ("claude-haiku-5-5", Usage(input=100_000), 0.01),
    ("claude-haiku-5-5", Usage(input=200_000), 0.10),
    ("gpt-4o-2024-08-06", Usage(output=1_000_000), 10.0),
])
def test_prices(model, usage, expected):
    assert cost_usd(model, usage) == pytest.approx(expected)


def test_an_unknown_model_is_billed_as_the_most_expensive():
    usage = Usage(input=1000, output=1000)
    assert cost_usd("brand-new", usage) >= max(cost_usd(m, usage) for m in PRICES)
    assert cost_usd("brand-new", usage, {"brand-new": {"input": 1, "output": 1}}) == pytest.approx(0.002)


# -- configuration ---------------------------------------------------------------


def problems(raw, today=date(2026, 12, 27)):
    return check_config(with_defaults(raw), today)


def test_defaults_are_sound():
    assert problems({}) == []
    assert ai_settings(with_defaults({})).model == "gpt-6.2-sol"
    assert ai_settings(with_defaults({"ai": {"provider": "anthropic"}})).model == "claude-opus-5-6"


def test_the_example_config_is_sound():
    example = Path(__file__).parent.parent / "config.example.yaml"
    assert check_config(load_config(example), date(2026, 12, 27)) == []


@pytest.mark.parametrize("raw, level, text", [
    ({"ai": {"provider": "bard"}}, "error", "ai.provider"),
    ({"ai": {"provider": "anthropic", "model": "gpt-6.2-sol"}}, "error", "Change one of them"),
    ({"ai": {"effort": "extreme"}}, "error", "ai.effort"),
    ({"ai": {"model": "gpt-5.1-codex-mini"}}, "warning", "was shut down on 2026-07-23"),
    ({"ai": {"model": "gpt-4o"}}, "warning", "shuts down on 2027-01-14"),
    ({"reveiw": {}}, "warning", "unknown section 'reveiw'"),
    ({"budget": {"montly_usd": 5}}, "warning", "budget.montly_usd"),
    ({"repositories": [{"slug": "a"}, {"slug": "a"}]}, "error", "listed twice"),
    ({"repositories": [{"name": "x"}]}, "error", "no slug"),
])
def test_mistakes_are_explained(raw, level, text):
    assert any(found == level and text in message for found, message in problems(raw))


def test_a_config_from_the_first_version_still_works():
    raw = {"ai": {"provider": "openai", "model": "gpt-6-luna", "max_tokens": 30000, "prompt_generator_model": "gpt-4o"}}
    assert ai_settings(with_defaults(raw)).max_output_tokens == 30000
    raw["ai"].update(provider="anthropic", model="claude-opus-5-6")
    # A generator model from the other vendor could never work
    assert ai_settings(with_defaults(raw)).prompt_generator_model == "claude-opus-5-6"


def test_a_missing_file_is_explained():
    with pytest.raises(ConfigError, match="config.example.yaml"):
        load_config("config.yaml")
    Path("config.yaml").mkdir()  # what Docker does
    with pytest.raises(ConfigError, match="is a folder"):
        load_config("config.yaml")


# -- ticket keys -------------------------------------------------------------------


@pytest.mark.parametrize("title, branch, project, keys", [
    ("SHOP-42: Filter", "x", None, ["SHOP-42"]),
    ("Use SHA-256 and UTF-8", "x", None, []),
    ("Fix", "feature/SHOP-42-filter", None, ["SHOP-42"]),
    ("Fix", "feature/shop-42_filter", "SHOP", ["SHOP-42"]),
    ("Fix", "bugfix-12", None, []),
    ("SHOP-1 OPS-2", "x", "OPS", ["OPS-2"]),
    ("SHOP-1 OPS-2 X-3", "x", "ops, shop", ["OPS-2", "SHOP-1"]),
])
def test_ticket_keys(title, branch, project, keys):
    pr = PULL_REQUEST.model_copy(update={"title": title, "source_branch": branch, "description": None})
    assert extract_ticket_keys(pr, project) == keys


def test_month_spending_starts_on_the_first():
    Path("metrics").mkdir()
    now = datetime.now()
    first = now.replace(day=1)
    Path(f"metrics/reviews_{first:%Y-%m-%d}.jsonl").write_text('{"cost_usd": 2}\n')
    assert Metrics().spent_this_month_usd() == 2
