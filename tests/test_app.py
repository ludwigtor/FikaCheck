"""The polling loop, and the commands people run."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import SECRET_VARS

import main as reviewer
import review_pr
from src.app import App
from src.demo import HEAD, PULL_REQUEST, SLUG, DemoProvider, answer, demo_backend
from src.llm.base import LLMError
from src.llm.scripted import ScriptedBackend
from src.providers import PROVIDER_CLASSES
from src.state_manager import StateManager
from src.status_board import read_status

ROOT = Path(__file__).parent.parent


def write_config(**changes):
    config = {
        "git": {"default_provider": "github"},
        "repositories": [{"slug": SLUG, "name": "Shop", "enabled": True}],
        "indexing": {"enabled": False},
        **changes,
    }
    Path("config.yaml").write_text(yaml.safe_dump(config))


@pytest.fixture
def host(monkeypatch):
    """The demo repository, reached the way a real one is."""
    provider = DemoProvider()
    monkeypatch.setitem(PROVIDER_CLASSES, "github", lambda config: provider)
    return provider


def already_known():
    StateManager("data/reviewed_prs.json").mark_all_seen(SLUG, [])


def problems():
    return [p["message"] for p in read_status()["problems"]]


def test_existing_pull_requests_are_left_alone(host):
    write_config()
    backend = ScriptedBackend([answer()])
    app = App(backend=backend)
    app.poll()
    assert not backend.conversations and not host.comments
    host.prs[0].source_commit = "d" * 40
    app.poll()
    assert len(backend.conversations) == 1 and host.comments


def test_a_new_pull_request_is_reviewed_and_remembered_after_a_restart(host):
    write_config()
    already_known()
    App(backend=demo_backend()).poll()
    assert len(host.inline) == 1
    App(backend=demo_backend()).poll()
    assert len(host.inline) == 1


def test_drafts_wait_until_they_are_ready(host):
    write_config()
    already_known()
    host.prs[0].state = "DRAFT"
    app = App(backend=ScriptedBackend([answer()]))
    assert app.poll() == []
    host.prs[0].state = "OPEN"
    assert len(app.poll()) == 1


def test_one_host_failing_does_not_stop_the_others(host, monkeypatch):
    class Broken(DemoProvider):
        name = "gitlab"
        last_error = "401 token expired"

        def get_open_pull_requests(self, slug):
            return None

    monkeypatch.setitem(PROVIDER_CLASSES, "gitlab", lambda config: Broken())
    write_config(repositories=[
        {"slug": "x/broken", "provider": "gitlab", "enabled": True},
        {"slug": "x/no-token", "provider": "bitbucket", "enabled": True},
        {"slug": SLUG, "enabled": True},
    ])
    already_known()
    assert len(App(backend=ScriptedBackend([answer()])).poll()) == 1
    assert any("401 token expired" in m for m in problems())
    assert any("BITBUCKET" in m for m in problems())


def test_a_broken_config_keeps_the_last_good_one(host):
    write_config()
    already_known()
    app = App(backend=ScriptedBackend([answer()]))
    Path("config.yaml").write_text("ai: false")
    app.reload_config()
    assert "last working version" in problems()[0]
    Path("config.yaml").write_text("repositories: [")
    assert len(app.poll()) == 1
    assert "last working version" in problems()[0]
    write_config()
    app.poll()
    assert problems() == []


def test_the_warning_about_a_failed_review_goes_when_the_pull_request_closes(host):
    write_config()
    already_known()
    app = App(backend=ScriptedBackend([LLMError("permanent", "declined")]))
    app.poll()
    app.poll()
    assert "declined" in problems()[0]
    host.prs = []
    app.poll()
    assert problems() == []


def test_a_missing_key_is_shown_and_loses_nothing(host, monkeypatch):
    write_config(ai={"provider": "anthropic"})
    already_known()
    app = App()
    assert app.poll() == []
    assert "ANTHROPIC_API_KEY" in problems()[0]
    assert StateManager("data/reviewed_prs.json").get(SLUG, PULL_REQUEST.id) is None


def test_the_model_can_be_changed_while_running(host, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    write_config()
    app = App()
    app.reload_config()
    first = app._current_backend()
    assert app._settings.label == "openai/gpt-6.2-sol"
    assert app._current_backend() is first
    write_config(ai={"provider": "anthropic", "model": "claude-sonnet-5-6"})
    app.reload_config()
    assert app._current_backend() is not first
    assert app._settings.label == "anthropic/claude-sonnet-5-6"


# -- dry run ---------------------------------------------------------------


def files():
    return {p.as_posix() for p in Path().rglob("*") if p.is_file()}


def test_dry_run_of_the_loop_leaves_no_trace(host, monkeypatch, capsys):
    write_config()
    already_known()
    before = files()
    monkeypatch.setattr(sys, "argv", ["main.py", "--once", "--dry-run"])
    assert reviewer.main() == 0
    assert not host.comments and not host.inline and not host.approved
    assert files() == before
    assert "would be reviewed" in capsys.readouterr().err


def test_dry_run_of_one_pull_request(host, monkeypatch, capsys):
    write_config()
    monkeypatch.setattr(sys, "argv", ["review_pr.py", "--repo", SLUG, "--pr", "7", "--dry-run"])
    assert review_pr.main() == 0
    out = capsys.readouterr().out
    assert "=== System prompt ===" in out and "find_orders(customer, status)" in out
    assert "Nothing was sent" in out and "gpt-6.2-sol" in out
    assert not host.comments and files() == {"config.yaml"}


@pytest.mark.parametrize("argv, message", [
    (["--repo", "x/unknown", "--pr", "7"], "is not in config.yaml"),
    (["--repo", SLUG, "--pr", "8"], "not an open pull request"),
    (["--repo", SLUG, "--pr", "7"], "OPENAI_API_KEY"),
])
def test_review_command_explains_mistakes(host, monkeypatch, capsys, argv, message):
    write_config()
    monkeypatch.setattr(sys, "argv", ["review_pr.py", *argv])
    assert review_pr.main() == 2
    assert message in capsys.readouterr().err


def test_demo_needs_nothing_at_all(tmp_path):
    """In a process of its own: no config, no keys, no network."""
    run = subprocess.run(
        [sys.executable, str(ROOT / "review_pr.py"), "--demo"],
        capture_output=True, cwd=tmp_path, timeout=60, encoding="utf-8",
        env={k: v for k, v in os.environ.items() if k not in SECRET_VARS},
    )
    assert run.returncode == 0, run.stderr
    assert "Customer name is pasted into the SQL query" in run.stdout
    assert list(tmp_path.iterdir()) == []


# -- checking the setup ------------------------------------------------------


def test_check_fails_without_a_key_and_passes_with_one(host, monkeypatch):
    write_config()
    monkeypatch.setattr(sys, "argv", ["main.py", "--check"])
    assert reviewer.main() == 1
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert reviewer.main() == 0


def test_a_missing_config_is_explained(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py"])
    assert reviewer.main() == 2
    assert "config.example.yaml" in capsys.readouterr().err


def test_state_file_has_the_reviewed_commit(host):
    write_config()
    already_known()
    App(backend=ScriptedBackend([answer()])).poll()
    saved = json.loads(Path("data/reviewed_prs.json").read_text(encoding="utf-8"))
    assert saved[SLUG]["7"]["head_sha"] == HEAD
