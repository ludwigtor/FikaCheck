"""The three git hosts against a fake server."""

import pytest

from src.diffs import parse_diff
from src.providers import get_provider_for_repo
from src.providers.bitbucket import BitbucketProvider
from src.providers.github import GitHubProvider
from src.providers.gitlab import GitLabProvider

BODY = "@@ -1 +1 @@\n-gammal\n+räksmörgås\n"
DIFF = f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n{BODY}"
OLD, NEW = "a" * 40, "b" * 40


@pytest.fixture
def github(server, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test")
    return GitHubProvider({"git": {"github": {"base_url": server.url, "owner": "me"}}})


@pytest.fixture
def gitlab(server, monkeypatch):
    monkeypatch.setenv("GITLAB_TOKEN", "test")
    return GitLabProvider({"git": {"gitlab": {"base_url": server.url}}})


@pytest.fixture
def bitbucket(server, monkeypatch):
    monkeypatch.setenv("BITBUCKET_ACCESS_TOKEN", "test")
    monkeypatch.setenv("BITBUCKET_USERNAME", "me")
    return BitbucketProvider({"git": {"bitbucket": {"base_url": server.url, "workspace": "ws"}}})


# -- shared behaviour ------------------------------------------------------


def test_no_answer_is_not_the_same_as_no_pull_requests(server, github, no_waiting):
    server.on("GET", "/repos/me/app/pulls", {"message": "Bad credentials"}, status=401)
    server.on("GET", "/repos/me/empty/pulls", [])
    assert github.get_open_pull_requests("app") is None
    assert "Bad credentials" in github.last_error
    assert github.get_open_pull_requests("empty") == [] and github.last_error is None


def test_an_empty_diff_is_not_an_error(server, github):
    server.on("GET", "/repos/me/app/pulls/1", "")
    assert github.get_pull_request_diff("app", 1) == ""
    assert github.get_pull_request_diff("app", 2) is None


def test_text_is_read_as_utf8_when_the_host_does_not_say(server, bitbucket):
    path = "/repositories/ws/app/pullrequests/1/diff"
    server.on("GET", path, DIFF.encode(), headers={"Content-Type": "text/plain"})
    assert "räksmörgås" in bitbucket.get_pull_request_diff("app", 1)


def test_a_server_error_is_retried_but_a_comment_is_never_posted_twice(server, github, no_waiting):
    server.on("GET", "/repos/me/app/pulls/1", "", status=503)
    server.on("GET", "/repos/me/app/pulls/1", DIFF)
    server.on("POST", "/repos/me/app/issues/1/comments", "", status=503)
    assert github.get_pull_request_diff("app", 1)
    assert not github.post_comment("app", 1, "hi")
    assert len(server.calls("POST", "/repos/me/app/issues/1/comments")) == 1


def test_waits_as_long_as_the_host_asks(server, github, no_waiting):
    server.on("GET", "/repos/me/app/pulls/1", "", status=429, headers={"Retry-After": "7"})
    server.on("GET", "/repos/me/app/pulls/1", DIFF)
    assert github.get_pull_request_diff("app", 1)
    assert 7 in no_waiting


def test_special_characters_in_paths_are_escaped(server, github):
    server.on("GET", "/repos/me/app/contents/a dir/#1?.py", "x = 1")
    assert github.get_file_content("app", "a dir/#1?.py", NEW) == "x = 1"
    assert server.requests[-1]["query"] == {"ref": [NEW]}


def test_missing_credentials_are_explained():
    with pytest.raises(ValueError, match="GITHUB_TOKEN"):
        get_provider_for_repo({}, {}, {"slug": "a/b", "provider": "github"})
    with pytest.raises(ValueError, match="Unknown git provider 'svn'"):
        get_provider_for_repo({}, {}, {"slug": "a", "provider": "svn"})


# -- what changed since the last review ------------------------------------


@pytest.mark.parametrize("status, parents, kind", [
    ("ahead", [1, 1], "linear"), ("ahead", [1, 2], "merged"), ("diverged", [1], "unknown"),
])
def test_github_compare(server, github, status, parents, kind):
    path = f"/repos/me/app/compare/{OLD}...{NEW}"
    data = {"status": status, "total_commits": len(parents), "commits": [{"parents": [{}] * n} for n in parents]}
    server.on("GET", path, lambda r: DIFF if "diff" in r["headers"]["Accept"] else data)
    changes = github.get_changes_since("app", OLD, NEW)
    assert changes.kind == kind
    assert bool(changes.diff) is (kind != "unknown")


def test_github_compare_with_more_commits_than_it_lists(server, github):
    data = {"status": "ahead", "total_commits": 300, "commits": [{"parents": [{}]}] * 250}
    server.on("GET", f"/repos/me/app/compare/{OLD}...{NEW}", data)
    assert github.get_changes_since("app", OLD, NEW).kind == "unknown"


@pytest.mark.parametrize("base, parents, kind", [
    (OLD, [1, 1], "linear"), (OLD, [2], "merged"), ("c" * 40, [1], "unknown"),
])
def test_gitlab_compare(server, gitlab, base, parents, kind):
    repo = "/api/v4/projects/g/app/repository"
    server.on("GET", f"{repo}/merge_base", {"id": base})
    server.on("GET", f"{repo}/compare", {
        "commits": [{"parent_ids": ["x"] * n} for n in parents],
        "diffs": [{"old_path": "a.py", "new_path": "a.py", "diff": BODY}],
    })
    changes = gitlab.get_changes_since("g/app", OLD, NEW)
    assert changes.kind == kind
    if kind != "unknown":
        assert server.calls("GET", f"{repo}/compare")[0]["query"]["straight"] == ["true"]
        assert parse_diff(changes.diff)[0].added == 1


@pytest.mark.parametrize("base, parents, kind", [
    (OLD, [1, 1], "linear"), (OLD, [2], "merged"), ("c" * 40, [1], "unknown"),
])
def test_bitbucket_compare(server, bitbucket, base, parents, kind):
    repo = "/repositories/ws/app"
    server.on("GET", f"{repo}/merge-base/{NEW}..{OLD[:12]}", {"hash": base})
    server.on("GET", f"{repo}/commits/{NEW}", {"values": [{"parents": [{}] * n} for n in parents]})
    server.on("GET", f"{repo}/diff/{NEW}..{OLD[:12]}", DIFF)
    # Bitbucket lists pull requests with shortened hashes
    assert bitbucket.get_changes_since("app", OLD[:12], NEW).kind == kind


@pytest.mark.parametrize("name", ["github", "gitlab", "bitbucket"])
def test_an_error_while_comparing_means_review_everything(request, name, no_waiting):
    provider = request.getfixturevalue(name)
    assert provider.get_changes_since("g/app", OLD, NEW).kind == "unknown"


# -- archives and branches -------------------------------------------------


def test_branch_heads_and_archives(server, github, gitlab, bitbucket):
    server.on("GET", "/repos/me/app/commits/feature/x", {"sha": NEW})
    server.on("GET", "/api/v4/projects/g/app/repository/branches/feature/x", {"commit": {"id": NEW}})
    server.on("GET", "/repositories/ws/app/refs/branches/feature/x", {"target": {"hash": NEW}})
    server.on("GET", f"/repos/me/app/zipball/{NEW}", b"zip")
    server.on("GET", "/api/v4/projects/g/app/repository/archive.zip", b"zip")
    server.on("GET", f"/ws/app/get/{NEW}.zip", b"zip")
    for provider, slug in ((github, "app"), (gitlab, "g/app"), (bitbucket, "app")):
        assert provider.get_branch_head(slug, "feature/x") == NEW
        assert provider.download_archive(slug, NEW) == b"zip"
        assert provider.get_branch_head(slug, "gone") is None


# -- one host at a time ----------------------------------------------------


def test_github_puts_a_huge_diff_together_file_by_file(server, github):
    server.on("GET", "/repos/me/app/pulls/1", {"message": "too large"}, status=406)
    server.on("GET", "/repos/me/app/pulls/1/files", [
        {"filename": "a.py", "patch": BODY.rstrip(), "changes": 2},
        {"filename": "huge.py", "changes": 90000},
        {"filename": "logo.png", "changes": 0},
    ])
    a, huge, logo = parse_diff(github.get_pull_request_diff("app", 1))
    assert a.added == 1 and huge.omitted and not logo.omitted


def test_github_says_so_when_it_does_not_list_every_file(server, github, monkeypatch):
    monkeypatch.setattr("src.providers.github.MAX_LISTED_FILES", 2)
    server.on("GET", "/repos/me/app/pulls/1", {"message": "too large"}, status=406)
    server.on("GET", "/repos/me/app/pulls/1/files", [
        {"filename": name, "patch": BODY.rstrip(), "changes": 2} for name in ("a.py", "b.py")
    ])
    *listed, rest = parse_diff(github.get_pull_request_diff("app", 1))
    assert len(listed) == 2 and rest.omitted and rest.path == "everything after the first 2 files"


def test_gitlab_position_for_new_and_unchanged_lines(server, gitlab):
    mr = "/api/v4/projects/g/app/merge_requests/3"
    server.on("GET", mr, {"diff_refs": {"base_sha": "1", "head_sha": "2", "start_sha": "3"}})
    server.on("POST", f"{mr}/discussions", {})
    gitlab.post_inline_comment("g/app", 3, "new.py", 5, "x", NEW, old_path="old.py")
    gitlab.post_inline_comment("g/app", 3, "new.py", 6, "x", NEW, old_path="old.py", old_line=4)
    added, unchanged = (r["body"]["position"] for r in server.calls("POST", f"{mr}/discussions"))
    assert added["old_path"] == "old.py" and "old_line" not in added
    assert unchanged["old_line"] == 4 and unchanged["new_line"] == 6


def test_gitlab_diffs_it_refuses_to_show(server, gitlab):
    server.on("GET", "/api/v4/projects/g/app/merge_requests/3/diffs", [
        {"old_path": "a.py", "new_path": "a.py", "diff": "", "too_large": True},
    ])
    assert parse_diff(gitlab.get_pull_request_diff("g/app", 3))[0].omitted


def test_bitbucket_approval_has_no_content_type_without_a_body(server, bitbucket):
    path = "/repositories/ws/app/pullrequests/1/approve"
    server.on("POST", path, {})
    assert bitbucket.approve_pull_request("app", 1)
    assert "Content-Type" not in server.calls("POST", path)[0]["headers"]


def test_github_inline_comment(server, github):
    path = "/repos/me/app/pulls/1/comments"
    server.on("POST", path, {})
    assert github.post_inline_comment("app", 1, "a.py", 3, "hello", NEW, old_path="b.py", old_line=2)
    assert server.calls("POST", path)[0]["body"] == {
        "body": "hello", "commit_id": NEW, "path": "a.py", "line": 3, "side": "RIGHT",
    }
