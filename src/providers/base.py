"""
Git provider base class.

A GitProvider knows how to talk to one git hosting service (GitHub,
Bitbucket, ...): list open pull requests, fetch diffs and files, and
post review comments. The review engine only ever talks to this
interface, so adding a new host means implementing one subclass.
"""

import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import requests
from loguru import logger

from src.models import PRInfo

# Cap on how long we'll wait when the server asks us to back off.
_MAX_RETRY_AFTER_SECONDS = 60
_MAX_RETRIES_ON_RATE_LIMIT = 3


class GitProvider(ABC):
    """Abstract base for git hosting providers."""

    #: Short identifier used in config.yaml (`provider: github`)
    name: str = "base"

    # ------------------------------------------------------------------
    # HTTP helper with rate-limit handling
    # ------------------------------------------------------------------

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        """
        Wrap requests.request with rate-limit retry handling.

        Retries on 429 (and provider-specific rate-limit responses via
        _is_rate_limited), honoring Retry-After when present. Returns the
        Response so callers can still check status codes like 404 themselves.
        """
        kwargs.setdefault("auth", getattr(self, "auth", None))
        kwargs.setdefault("headers", getattr(self, "headers", None))
        kwargs.setdefault("timeout", 15)

        for attempt in range(_MAX_RETRIES_ON_RATE_LIMIT + 1):
            response = requests.request(method, url, **kwargs)
            if not self._is_rate_limited(response):
                return response

            retry_after_raw = response.headers.get("Retry-After", "")
            try:
                wait = int(retry_after_raw)
            except (TypeError, ValueError):
                wait = 5 * (attempt + 1)  # 5s, 10s, 15s, 20s
            wait = min(wait, _MAX_RETRY_AFTER_SECONDS)

            if attempt < _MAX_RETRIES_ON_RATE_LIMIT:
                logger.warning(
                    f"{self.name} rate limited on {method} {url} — sleeping {wait}s "
                    f"(attempt {attempt + 1}/{_MAX_RETRIES_ON_RATE_LIMIT + 1})"
                )
                time.sleep(wait)
            else:
                logger.error(
                    f"{self.name} rate limit persisted after {attempt + 1} attempts on {url}"
                )

        return response  # last rate-limited response; caller's raise_for_status will fire

    def _is_rate_limited(self, response: requests.Response) -> bool:
        """Override for providers with non-429 rate-limit signalling."""
        return response.status_code == 429

    # ------------------------------------------------------------------
    # Interface
    # ------------------------------------------------------------------

    @abstractmethod
    def test_connection(self) -> bool:
        """Verify credentials work. Returns True on success."""

    @abstractmethod
    def get_open_pull_requests(self, repo_slug: str) -> Optional[List[PRInfo]]:
        """
        List open pull requests for a repository.

        Returns [] when the repo genuinely has no open PRs, and None on
        API errors — callers must not treat an error as "no PRs" (state
        cleanup and bootstrap would act on bad data).
        """

    @abstractmethod
    def get_pull_request_diff(self, repo_slug: str, pr_id: int) -> str:
        """Fetch the unified diff for a pull request. Empty string on failure."""

    @abstractmethod
    def get_file_content(
        self, repo_slug: str, file_path: str, ref: str = "HEAD"
    ) -> Optional[str]:
        """Fetch raw file content at a commit/branch, or None if not found."""

    @abstractmethod
    def list_directory(
        self, repo_slug: str, dir_path: str = "", ref: str = "HEAD"
    ) -> Optional[List[Dict[str, Any]]]:
        """
        List a directory in the repo.

        Returns a list of dicts with keys: type ("commit_file" or
        "commit_directory"), path, size — or None if the path doesn't exist.
        """

    @abstractmethod
    def post_comment(self, repo_slug: str, pr_id: int, comment: str) -> bool:
        """Post a top-level comment on a pull request."""

    @abstractmethod
    def post_inline_comment(
        self,
        repo_slug: str,
        pr_id: int,
        file_path: str,
        line_number: int,
        comment: str,
        commit_sha: Optional[str] = None,
    ) -> bool:
        """
        Post an inline comment at a file/line in a pull request.

        commit_sha is the PR head commit; some providers (GitHub) require it.
        """

    @abstractmethod
    def approve_pull_request(self, repo_slug: str, pr_id: int) -> bool:
        """Approve a pull request."""
