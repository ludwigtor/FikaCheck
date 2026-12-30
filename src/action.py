"""
One review inside GitHub Actions (see action.yml). The exit code decides
whether the check passes, so the job can be required before merging.

Differences from the polling reviewer:
- Every push gets a review of the whole pull request. Reviewing only the new
  commits would turn the check green while an earlier critical finding remains.
- The summary comment is updated in place, and a finding already commented on
  isn't posted again.
- A review that couldn't be done fails the check. It must not look approved.

The code of the pull request is never checked out or run. Settings are read
from the branch it targets, so a pull request can't relax its own review.
"""

import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
import yaml
from loguru import logger

from src.ai_reviewer import AIReviewer
from src.comments import HEADER, summary_comment
from src.config import (
    API_KEY_VARS,
    ConfigError,
    ai_settings,
    check_config,
    env,
    vendor_of,
    with_defaults,
)
from src.llm import LLMError, create_backend
from src.metrics import Metrics
from src.models import PRInfo, ReviewResult
from src.pipeline import MAX_ATTEMPTS, ReviewPipeline, StopReviewing
from src.providers.github import GitHubProvider
from src.state_manager import StateManager
from src.status_board import StatusBoard
from src.tickets import create_ticket_provider

SETTINGS_FILE = ".github/fikacheck.yml"
BOT = "github-actions[bot]"  # who comments with the token every run gets
FAIL_ON = {"critical": ("critical",), "warning": ("critical", "warning"), "never": ()}
RETRY_PAUSE_SECONDS = 20


class CannotReview(Exception):
    """The message explains to the user why, and what to do."""


class ActionProvider(GitHubProvider):
    """Keeps one summary per pull request and doesn't repeat itself."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self._login: Optional[str] = None
        self._inline_before: Optional[List[Dict[str, Any]]] = None

    def settings_text(self, repo_slug: str, branch: str) -> Optional[str]:
        """The settings file, or None if there is none. Raises if GitHub couldn't say."""
        url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/contents/{SETTINGS_FILE}"
        headers = {**self.headers, "Accept": "application/vnd.github.raw+json"}
        response = self._request("GET", url, headers=headers, params={"ref": branch}, timeout=20)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return self._text(response)

    def _author(self) -> str:
        """Who our comments are from. Only a personal token may ask GitHub that."""
        if self._login is None:
            try:
                self._login = self._get_json(f"{self.base_url}/user", timeout=10)["login"]
            except Exception:
                self._login = BOT
        return self._login

    def _own(self, url: str) -> List[Dict[str, Any]]:
        author = self._author()
        comments, params = [], {"per_page": 100}
        while url:
            response = self._request("GET", url, params=params, timeout=15)
            response.raise_for_status()
            comments += [c for c in response.json() if (c.get("user") or {}).get("login") == author]
            url, params = response.links.get("next", {}).get("url"), None
        return comments

    def _earlier(self, url: str) -> List[Dict[str, Any]]:
        try:
            return self._own(url)
        except Exception as e:
            # A repeated comment is better than a missing one
            logger.warning(f"Could not read earlier comments: {self._explain(e)}")
            return []

    def post_comment(self, repo_slug: str, pr_id: int, comment: str) -> bool:
        repo = f"{self.base_url}/repos/{self._repo_path(repo_slug)}"
        first_line = comment.split("\n", 1)[0]
        same = [
            c for c in self._earlier(f"{repo}/issues/{pr_id}/comments")
            if (c.get("body") or "").split("\n", 1)[0].strip() == first_line.strip()
        ]
        if same:
            try:
                url = f"{repo}/issues/comments/{same[-1]['id']}"
                self._request("PATCH", url, json={"body": comment}, timeout=10).raise_for_status()
                return True
            except Exception as e:
                logger.warning(f"Could not update the earlier comment: {self._explain(e)}")
        return super().post_comment(repo_slug, pr_id, comment)

    def post_inline_comment(self, repo_slug, pr_id, file_path, line_number, comment, **position) -> bool:
        def kind(text: str) -> str:  # "🔴 **Security"
            return text.split(":", 1)[0]

        def title(text: str) -> str:
            return text.split("\n", 1)[0]

        if self._inline_before is None:  # from earlier runs, not from this one
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/pulls/{pr_id}/comments"
            self._inline_before = self._earlier(url)
        # GitHub moves `line` along as the code around it changes. The model
        # words the same finding differently each time, so the title may differ,
        # but each earlier comment only stands for one finding.
        same = [
            c for c in self._inline_before
            if (c.get("path"), c.get("line")) == (file_path, line_number)
            and kind(c.get("body") or "") == kind(comment)
        ]
        if same:
            same.sort(key=lambda c: title(c.get("body") or "") != title(comment))
            self._inline_before.remove(same[0])
            logger.info(f"Already commented on {file_path}:{line_number}")
            return True
        return super().post_inline_comment(repo_slug, pr_id, file_path, line_number, comment, **position)


def read_event() -> Tuple[str, PRInfo, bool]:
    """Returns (repository, pull request, whether it comes from a fork)."""
    if env("GITHUB_EVENT_NAME") != "pull_request":
        raise CannotReview("FikaCheck only runs on the pull_request event. Check `on:` in the workflow.")
    event = json.loads(Path(env("GITHUB_EVENT_PATH")).read_text(encoding="utf-8"))
    data = event["pull_request"]
    slug = env("GITHUB_REPOSITORY")
    head_repo = ((data.get("head") or {}).get("repo") or {}).get("full_name")
    return slug, GitHubProvider._parse_pr_data(data), head_repo != slug


def read_settings(provider: ActionProvider, slug: str, branch: str) -> Dict[str, Any]:
    try:
        text = provider.settings_text(slug, branch)
    except requests.RequestException as e:
        # Going on with the defaults could mean a milder review than chosen
        raise CannotReview(f"{SETTINGS_FILE} could not be read: {provider._explain(e)}") from e
    try:
        raw = yaml.safe_load(text) if text else {}
    except yaml.YAMLError as e:
        raise CannotReview(f"{SETTINGS_FILE} is not valid YAML: {e}") from e
    if raw is not None and not isinstance(raw, dict):
        raise CannotReview(f"{SETTINGS_FILE} should contain settings, like config.example.yaml")
    config = with_defaults(raw or {})

    chosen = (raw or {}).get("ai") or {}
    if env("FIKACHECK_MODEL"):
        config["ai"]["model"] = env("FIKACHECK_MODEL")
        config["ai"]["provider"] = vendor_of(env("FIKACHECK_MODEL")) or config["ai"]["provider"]
    elif not chosen.get("provider"):
        keys = [vendor for vendor, name in API_KEY_VARS.items() if env(name)]
        config["ai"]["provider"] = vendor_of(chosen.get("model") or "") or (keys or ["openai"])[0]
    if env("FIKACHECK_EFFORT"):
        config["ai"]["effort"] = env("FIKACHECK_EFFORT")

    for level, message in check_config(config):
        if level == "error":
            raise CannotReview(f"Settings: {message}")
        logger.warning(f"Settings: {message}")

    config["review"]["incremental"] = False
    config["polling"]["settle_minutes"] = 0
    config["indexing"]["enabled"] = False
    return config


def review(backend=None) -> Tuple[Optional[ReviewResult], PRInfo]:
    """Review the pull request of this run. A result of None means nothing to review."""
    slug, pr, from_fork = read_event()
    if pr.state == "DRAFT":
        logger.info("Drafts are reviewed when they are marked as ready")
        return None, pr

    base = {"git": {"github": {"base_url": env("GITHUB_API_URL") or "https://api.github.com"}}}
    provider = ActionProvider(base)
    config = read_settings(provider, slug, pr.destination_branch)

    if backend is None:
        settings = ai_settings(config)
        key = API_KEY_VARS[settings.provider]
        if not env(key):
            reason = (
                "GitHub gives no secrets to pull requests from forks. Review this one by hand."
                if from_fork else
                "Add it as a repository secret and pass it to the action. "
                "Dependabot has a separate list of secrets."
            )
            raise CannotReview(f"There is no {key} in this run. {reason}")
        backend = create_backend(settings)
    try:
        tickets = create_ticket_provider(config)
    except ValueError as e:
        logger.warning(f"Reviewing without ticket context. {e}")
        tickets = None

    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        state = StateManager(str(folder / "state.json"))
        board = StatusBoard(folder / "status.json")
        pipeline = ReviewPipeline(
            config, AIReviewer(config, backend), state, Metrics(folder / "metrics"), board, tickets
        )
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                result = pipeline.process(provider, pr, {"slug": slug})
            except StopReviewing as e:
                raise CannotReview(str(e)) from e
            status = (state.get(slug, pr.id) or {}).get("status")
            if status == "skipped":
                return None, pr
            if status == "success":
                return result, pr
            if status == "failed":
                break
            if attempt < MAX_ATTEMPTS:
                time.sleep(RETRY_PAUSE_SECONDS * attempt)
        problems = " ".join(p["message"] for p in board.problems.values())
        raise CannotReview(problems or "The changes could not be read from GitHub.")


def verdict(result: Optional[ReviewResult], fail_on: str) -> Tuple[bool, str]:
    """Whether the check passes, and why."""
    if result is None:
        return True, "Nothing to review"
    if not result.files_changed:
        return False, "None of the changed files could be reviewed. They are listed on the pull request."
    blocking = [i for i in result.issues if i.severity in FAIL_ON[fail_on]]
    if blocking:
        titles = "; ".join(f"{i.title} ({i.file_path})" for i in blocking[:5])
        return False, f"{len(blocking)} finding(s) to fix before merging: {titles}"
    if result.left_out:
        paths = ", ".join(path for path, _ in result.left_out[:5])
        return False, (
            f"{len(result.left_out)} file(s) could not be reviewed: {paths}. Split the pull request, or change "
            f"review.max_prompt_tokens, max_file_tokens or ignore_files in {SETTINGS_FILE}."
        )
    return True, "No blocking findings"


def annotate(level: str, message: str) -> None:
    text = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level} title=FikaCheck::{text}", flush=True)


def main(backend=None) -> int:
    logger.remove()
    logger.add(sys.stderr, level=env("LOG_LEVEL") or "INFO", format="{level: <7} {message}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    fail_on = env("FIKACHECK_FAIL_ON") or "critical"
    if fail_on not in FAIL_ON:
        annotate("error", f"fail-on must be one of: {', '.join(FAIL_ON)}")
        return 1

    # GitHub obeys lines in the log that start with "::". What the pull
    # request and the model say ends up in the log, so that is switched off.
    pause = uuid.uuid4().hex
    print(f"::stop-commands::{pause}", flush=True)
    report = HEADER
    try:
        result, pr = review(backend)
        passed, message = verdict(result, fail_on)
        if result:
            report = summary_comment(result, pr)
    except (CannotReview, ConfigError, LLMError) as e:
        passed, message = False, str(e)
    except Exception as e:
        logger.opt(exception=True).error("Unexpected error")
        passed, message = False, f"Unexpected error: {type(e).__name__}. See the log."
    print(f"::{pause}::", flush=True)

    annotate("notice" if passed else "error", message)
    if env("GITHUB_STEP_SUMMARY"):
        with open(env("GITHUB_STEP_SUMMARY"), "a", encoding="utf-8") as f:
            f.write(f"{report}\n\n{'✅' if passed else '❌'} {message}\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
