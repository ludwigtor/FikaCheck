"""The GitHub Action, against a fake GitHub."""

import json
import re
from pathlib import Path

import pytest
import yaml
from conftest import SECRET_VARS

from src import action
from src.comments import HEADER
from src.config import ConfigError
from src.demo import DIFF, FILES, HEAD, answer, archive_of, finding, lookup
from src.llm.base import LLMError
from src.llm.scripted import ScriptedBackend

ROOT = Path(__file__).parent.parent
REPO = "/repos/me/shop"
LOOK = lookup("read_file", path="shop/web.py", start_line=1)
BOT = {"login": "github-actions[bot]"}


@pytest.fixture
def github(server, monkeypatch, tmp_path, no_waiting):
    """A pull request that has just been opened, and the environment of the run."""
    pull = {
        "number": 7, "title": "Filter orders", "body": "", "draft": False, "user": {"login": "sam"},
        "head": {"ref": "filter", "sha": HEAD, "repo": {"full_name": "me/shop"}}, "base": {"ref": "main"},
    }
    server.pull = pull

    def save():
        (tmp_path / "event.json").write_text(json.dumps({"pull_request": pull}))

    server.save = save
    save()
    for name, value in {
        "GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(tmp_path / "event.json"),
        "GITHUB_REPOSITORY": "me/shop", "GITHUB_API_URL": server.url, "GITHUB_TOKEN": "test",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("FIKACHECK_MODEL", "FIKACHECK_EFFORT", "FIKACHECK_FAIL_ON"):
        monkeypatch.delenv(name, raising=False)
    server.on("GET", f"{REPO}/pulls/7", DIFF)
    server.on("GET", f"{REPO}/zipball/{HEAD}", archive_of(FILES))
    server.on("GET", f"{REPO}/contents/shop/web.py", FILES["shop/web.py"])
    server.on("GET", f"{REPO}/issues/7/comments", [])
    server.on("GET", f"{REPO}/pulls/7/comments", [])
    server.on("POST", f"{REPO}/issues/7/comments", {})
    server.on("POST", f"{REPO}/pulls/7/comments", {})
    return server


def run(*script):
    return action.main(ScriptedBackend(list(script)))


def test_a_critical_finding_stops_the_merge(github, capsys, tmp_path):
    assert run(LOOK, answer(finding())) == 1
    assert github.calls("POST", f"{REPO}/pulls/7/comments")[0]["body"]["line"] == 8
    assert "::error title=FikaCheck::1 finding(s) to fix" in capsys.readouterr().out
    assert "Customer name is pasted" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_a_clean_review_lets_it_through(github, capsys):
    assert run(answer()) == 0
    assert "Looks good" in github.calls("POST", f"{REPO}/issues/7/comments")[0]["body"]["body"]
    assert "::notice" in capsys.readouterr().out


@pytest.mark.parametrize("fail_on, code", [("critical", 0), ("warning", 1), ("never", 0)])
def test_what_blocks_can_be_chosen(github, monkeypatch, fail_on, code):
    monkeypatch.setenv("FIKACHECK_FAIL_ON", fail_on)
    assert run(LOOK, answer(finding(severity="warning"))) == code


def test_a_partly_reviewed_pull_request_does_not_pass(github, capsys):
    text = "review: {max_file_tokens: 130}\n"
    github.on("GET", f"{REPO}/contents/.github/fikacheck.yml", text)
    assert run(answer()) == 1
    assert "could not be reviewed: shop/orders.py" in capsys.readouterr().out


def test_a_misspelled_limit_does_not_open_the_gate(github, monkeypatch):
    monkeypatch.setenv("FIKACHECK_FAIL_ON", "critcal")
    assert run(answer()) == 1


# -- a review that wasn't done must never look like an approval --------------


@pytest.mark.parametrize("error", [
    LLMError("config", "the key was refused"), LLMError("permanent", "the key was refused"),
])
def test_a_failed_review_fails_the_check(github, capsys, error):
    assert run(error) == 1
    assert "the key was refused" in capsys.readouterr().out


def test_temporary_errors_are_tried_again(github):
    busy = LLMError("transient", "busy")
    assert run(busy, busy, answer()) == 0
    assert run(busy, busy, busy, answer()) == 1


def test_unreadable_changes_fail_the_check(github):
    github.routes[("GET", f"{REPO}/pulls/7")] = [(500, {}, "")]
    assert run(answer()) == 1


def test_a_review_nobody_can_see_fails_the_check(github):
    github.routes[("POST", f"{REPO}/issues/7/comments")] = [(403, {}, {"message": "no"})]
    assert run(answer()) == 1


def test_an_unexpected_crash_fails_the_check(github, monkeypatch):
    monkeypatch.setattr(action, "read_event", lambda: 1 / 0)
    assert run(answer()) == 1


@pytest.mark.parametrize("fork, hint", [(False, "repository secret"), (True, "forks")])
def test_a_missing_key_is_explained(github, capsys, fork, hint):
    if fork:
        github.pull["head"]["repo"]["full_name"] = "stranger/shop"
        github.save()
    assert action.main() == 1
    assert hint in capsys.readouterr().out


def test_other_events_are_refused(github, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    assert run(answer()) == 1


def test_drafts_and_ignored_files_cost_nothing(github):
    backend = ScriptedBackend([])
    github.routes[("GET", f"{REPO}/pulls/7")] = [(200, {}, DIFF.replace("shop/orders.py", "a.lock").replace("README.md", "b.lock"))]
    assert action.main(backend) == 0
    github.pull["draft"] = True
    github.save()
    assert action.main(backend) == 0
    assert not backend.conversations


# -- the next push ---------------------------------------------------------------


def test_the_next_push_updates_instead_of_repeating(github):
    github.routes[("GET", f"{REPO}/issues/7/comments")] = [(200, {}, [
        {"id": 1, "user": {"login": "sam"}, "body": f"{HEADER}\nnot from the bot"},
        {"id": 2, "user": BOT, "body": f"{HEADER}\n\nold"},
    ])]
    github.routes[("GET", f"{REPO}/pulls/7/comments")] = [(200, {}, [
        {"user": BOT, "path": "shop/orders.py", "line": 8, "body": "🔴 **Security: SQL injection**"},
    ])]
    edits = []
    # The fake server has no PATCH handler, so the edit is caught on its way out
    request = action.ActionProvider._request

    def catch(self, method, url, **kwargs):
        if method != "PATCH":
            return request(self, method, url, **kwargs)
        edits.append((url, kwargs["json"]["body"]))
        return request(self, "GET", f"{self.base_url}{REPO}/pulls/7/comments")

    action.ActionProvider._request = catch
    try:
        assert run(LOOK, answer(finding())) == 1  # still there, still blocked
    finally:
        action.ActionProvider._request = request
    assert not github.calls("POST", f"{REPO}/pulls/7/comments")
    assert not github.calls("POST", f"{REPO}/issues/7/comments")
    assert len(edits) == 1 and edits[0][0].endswith("/issues/comments/2") and "1 issue found" in edits[0][1]


def comment_on(github, before, *findings, token_owner=None):
    """Runs a review and returns the titles of the new line comments."""
    if token_owner:
        github.on("GET", "/user", {"login": token_owner})
    path = f"{REPO}/pulls/7/comments"
    bot = {"login": token_owner} if token_owner else BOT

    def so_far(_):  # like GitHub, with what this run has just posted
        return before + [{"user": bot, **c["body"]} for c in github.calls("POST", path)]

    github.routes[("GET", path)] = [(200, {}, so_far)]
    run(LOOK, answer(*findings))
    posted = github.calls("POST", path)
    return [c["body"]["body"].split("\n")[0] for c in posted]


def test_two_findings_on_one_line_are_both_posted(github):
    first, second = finding(title="First"), finding(title="Second")
    assert len(comment_on(github, [], first, second)) == 2


def test_one_earlier_comment_only_stands_for_one_finding(github):
    before = [{"user": BOT, "path": "shop/orders.py", "line": 8, "body": "🔴 **Security: First**"}]
    posted = comment_on(github, before, finding(title="First"), finding(title="Second"))
    assert posted == ["🔴 **Security: Second**"]


@pytest.mark.parametrize("author, new", [("sam", 0), ("github-actions[bot]", 1)])
def test_a_personal_token_recognises_its_own_comments(github, author, new):
    before = [{"user": {"login": author}, "path": "shop/orders.py", "line": 8, "body": "🔴 **Security: x**"}]
    assert len(comment_on(github, before, finding(), token_owner="sam")) == new


# -- settings ----------------------------------------------------------------------


def settings(github, text=None):
    if text is not None:
        github.on("GET", f"{REPO}/contents/.github/fikacheck.yml", text)
    provider = action.ActionProvider({"git": {"github": {"base_url": github.url}}})
    return action.read_settings(provider, "me/shop", "main")


def test_settings_come_from_the_target_branch(github):
    config = settings(github, "review:\n  min_confidence: 0.9\n  incremental: true\n")
    assert config["review"]["min_confidence"] == 0.9
    assert config["review"]["incremental"] is False
    assert github.calls("GET", f"{REPO}/contents/.github/fikacheck.yml")[0]["query"] == {"ref": ["main"]}


@pytest.mark.parametrize("keys, model, text, expected", [
    (["ANTHROPIC_API_KEY"], "", None, "anthropic"),
    (["OPENAI_API_KEY"], "", None, "openai"),
    (["OPENAI_API_KEY", "ANTHROPIC_API_KEY"], "claude-sonnet-5-6", None, "anthropic"),
    (["OPENAI_API_KEY", "ANTHROPIC_API_KEY"], "", "ai: {provider: anthropic}", "anthropic"),
    (["OPENAI_API_KEY", "ANTHROPIC_API_KEY"], "", "ai: {model: claude-opus-5-6}", "anthropic"),
])
def test_the_vendor_follows_from_the_key_or_model(github, monkeypatch, keys, model, text, expected):
    for key in keys:
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("FIKACHECK_MODEL", model)
    assert settings(github, text)["ai"]["provider"] == expected


@pytest.mark.parametrize("text", ["a: [", "- list", "ai: {effort: extreme}", "ai: false"])
def test_broken_settings_are_refused(github, text):
    with pytest.raises((action.CannotReview, ConfigError)):
        settings(github, text)


@pytest.mark.parametrize("status", [403, 503])
def test_settings_that_cannot_be_read_are_not_taken_for_none(github, capsys, status):
    github.on("GET", f"{REPO}/contents/.github/fikacheck.yml", {"message": "no"}, status=status)
    assert run(answer()) == 1
    assert "fikacheck.yml could not be read" in capsys.readouterr().out


# -- the log -----------------------------------------------------------------------


def test_the_log_cannot_give_github_orders(github, capsys):
    run(LOOK, answer(finding(title="x\n::add-path::/evil")))
    out = capsys.readouterr().out.splitlines()
    pause = re.fullmatch(r"::stop-commands::(\w+)", out[0]).group(1)
    after = out[out.index(f"::{pause}::") + 1:]
    assert [line.split(" ")[0] for line in after if line.startswith("::")] == ["::error"]


def test_action_file_passes_on_every_input():
    definition = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    steps = definition["runs"]["steps"]
    passed = " ".join(steps[-1]["env"].values())
    assert all(f"inputs.{name}" in passed for name in definition["inputs"])
    assert set(steps[-1]["env"]) <= {*SECRET_VARS, "FIKACHECK_MODEL", "FIKACHECK_EFFORT", "FIKACHECK_FAIL_ON"}
    # Pasted into a script, an input could run as code
    assert not any("${{" in step.get("run", "") for step in steps)
