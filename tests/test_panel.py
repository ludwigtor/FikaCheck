import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from control_panel import api
from src.demo import PULL_REQUEST, finding
from src.llm.base import LLMError
from src.llm.scripted import ScriptedBackend
from src.metrics import Metrics
from src.models import CodeIssue, ReviewResult
from src.status_board import StatusBoard


@pytest.fixture
def client():
    Path("config.yaml").write_text(yaml.safe_dump({
        "repositories": [{"name": "Shop", "slug": "me/shop", "enabled": True, "my_own_setting": 5}],
        "polling": {"interval_seconds": 60},
    }))
    return TestClient(api.app)


def saved():
    return yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))


def record(slug="me/shop", **result):
    Metrics().record_review(slug, PULL_REQUEST, ReviewResult(lines_changed=100, **result), 1)


def test_password(client, monkeypatch):
    monkeypatch.setenv("PANEL_PASSWORD", "kaffe-å-bulle")
    assert client.get("/api/repos").status_code == 401
    assert client.get("/api/repos", headers={"Authorization": "Bearer fel"}).status_code == 401
    right = {"Authorization": "Bearer kaffe-å-bulle".encode()}
    assert client.get("/api/repos", headers=right).status_code == 200
    assert client.get("/").status_code == 200


def test_add_change_and_remove_a_repository(client):
    assert client.post("/api/repos", json={"name": "API", "slug": " me/api/ "}).json()["repo"]["slug"] == "me/api"
    assert client.post("/api/repos", json={"name": "API", "slug": "me/api"}).status_code == 400
    assert client.put("/api/repos/me/api", json={"name": "API", "slug": "me/api", "enabled": False}).status_code == 200
    assert saved()["repositories"][1]["enabled"] is False
    assert client.delete("/api/repos/me/api").status_code == 200
    assert [r["slug"] for r in saved()["repositories"]] == ["me/shop"]
    assert client.delete("/api/repos/me/api").status_code == 404


def test_saving_keeps_what_the_panel_does_not_know_and_adds_no_defaults(client):
    client.put("/api/repos/me/shop", json={"name": "New name", "slug": "me/shop"})
    config = saved()
    assert config["repositories"][0] == {"name": "New name", "slug": "me/shop", "enabled": True, "my_own_setting": 5}
    assert set(config) == {"repositories", "polling"}


@pytest.mark.parametrize("slug", ["https://github.com/me/app", "", "../x", "me/ap p", "me//app"])
def test_slugs_that_could_not_work_are_refused(client, slug):
    assert client.post("/api/repos", json={"name": "x", "slug": slug}).status_code == 422


def test_dashboard_and_reviews(client):
    record(issues=[CodeIssue(**finding())])
    record("me/other")
    totals = client.get("/api/dashboard").json()
    assert totals["reviews"] == 2 and totals["by_category"] == {"security": 1}
    assert client.get("/api/repos").json()[0]["stats"]["reviews"] == 1
    (review,) = client.get("/api/reviews", params={"repo": "me/shop"}).json()
    assert review["url"] == "https://github.com/me/shop/pull/7" and review["title"] == PULL_REQUEST.title


def test_repositories_say_which_host_they_use(client):
    """The panel sends it back when saving. A guess would move the repository."""
    Path("config.yaml").write_text(yaml.safe_dump({
        "git": {"default_provider": "gitlab"},
        "repositories": [{"slug": "g/a"}, {"slug": "b", "provider": "bitbucket"}],
    }))
    assert [r["provider"] for r in client.get("/api/repos").json()] == ["gitlab", "bitbucket"]


def test_a_section_of_the_wrong_kind_is_explained(client):
    Path("config.yaml").write_text("ai: false\nrepositories: []\n")
    response = client.get("/api/ai")
    assert response.status_code == 500 and "'ai' should be a section" in response.json()["detail"]


def test_times_have_a_time_zone(client):
    """Without one the browser takes the container's UTC for local time."""
    record()
    board = StatusBoard()
    board.report("ai", "No key")
    board.polled()
    old = datetime(2026, 7, 1, 23, 30)  # as earlier versions saved it
    Path("metrics/reviews_2026-07-01.jsonl").write_text(json.dumps({"repo": "me/shop", "timestamp": old.isoformat()}))

    status = client.get("/api/reviewer/status").json()
    new_review, old_review = client.get("/api/reviews", params={"days": 0}).json()
    texts = [status["last_poll_at"], status["problems"][0]["since"], new_review["timestamp"], old_review["timestamp"]]
    assert all(datetime.fromisoformat(text).tzinfo for text in texts)
    assert datetime.fromisoformat(old_review["timestamp"]) == old.astimezone()


@pytest.mark.parametrize("provider, git, slug, url", [
    ("github", {"github": {"base_url": "https://git.corp/api/v3"}}, "a/b", "https://git.corp/a/b/pull/1"),
    ("github", {"github": {"owner": "a"}}, "b", "https://github.com/a/b/pull/1"),
    ("gitlab", {}, "g/s/b", "https://gitlab.com/g/s/b/-/merge_requests/1"),
    ("bitbucket", {"bitbucket": {"workspace": "w"}}, "b", "https://bitbucket.org/w/b/pull-requests/1"),
    ("bitbucket", {}, "b", None),
])
def test_links_to_pull_requests(client, provider, git, slug, url):
    Path("config.yaml").write_text(yaml.safe_dump({"git": git}))
    assert api.pull_request_url(provider, slug, 1) == url


def test_status_shows_problems(client):
    record()
    StatusBoard().report("ai", "The key was refused")
    status = client.get("/api/reviewer/status").json()
    assert status["paused"] is True
    assert status["problems"][0]["message"] == "The key was refused"
    client.post("/api/reviewer/start")
    assert client.get("/api/reviewer/status").json()["paused"] is False


def test_choosing_a_model(client, monkeypatch):
    choice = {"provider": "anthropic", "model": "claude-opus-5-6", "effort": "high"}
    refused = client.put("/api/ai", json=choice)
    assert refused.status_code == 400 and "ANTHROPIC_API_KEY" in refused.json()["detail"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-very-secret")
    answer = client.put("/api/ai", json=choice)
    assert answer.json()["model"] == "claude-opus-5-6" and saved()["ai"] == choice
    assert "sk-very-secret" not in answer.text
    vendors = {p["provider"]: p for p in answer.json()["providers"]}
    assert vendors["anthropic"]["has_key"] and not vendors["openai"]["has_key"]
    assert "claude-opus-5-6" in vendors["anthropic"]["models"]


def test_a_model_from_the_wrong_vendor_is_refused(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    before = saved()
    assert client.put("/api/ai", json={"provider": "anthropic", "model": "gpt-6.2-sol"}).status_code == 400
    assert saved() == before


def test_prompt_generator(client, monkeypatch):
    from src.llm.base import Turn

    backend = ScriptedBackend([Turn(stop="done", text=" You review Django. "), LLMError("config", "no key")])
    monkeypatch.setattr(api, "create_backend", lambda settings: backend)
    assert client.post("/api/generate-prompt", json={"tech_stack": "Django"}).json()["custom_prompt"] == "You review Django."
    failed = client.post("/api/generate-prompt", json={"tech_stack": "Django"})
    assert failed.status_code == 502 and failed.json()["detail"] == "no key"
