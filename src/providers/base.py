"""
Git provider base class.

A GitProvider knows how to talk to one git hosting service (GitHub,
GitLab, Bitbucket, ...): list open pull requests, fetch diffs and files, and
post review comments. The review engine only ever talks to this
interface, so adding a new host means implementing one subclass.
"""

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
from loguru import logger

from src.models import PRInfo

# Cap on how long we'll wait when the server asks us to back off.
_MAX_RETRY_AFTER_SECONDS = 60
_MAX_RETRIES = 3
_MAX_ARCHIVE_BYTES = 200_000_000


@dataclass
class ChangesSince:
    """
    What happened on a branch between two commits.

    kind:
      "linear"   only new commits on top. `diff` holds exactly those changes.
      "merged"   new commits including a merge, so `diff` also holds other
                 people's work.
      "unknown"  the old commit is gone (rebase, force push) or the host
                 could not say. `diff` is empty.
    """
    kind: str
    diff: str = ""


def quote_path(path: str) -> str:
    return quote(path.strip("/"), safe="/")


class GitProvider(ABC):
    """Abstract base for git hosting providers."""

    #: Short identifier used in config.yaml (`provider: github`)
    name: str = "base"

    # An incomplete PR list is not just a review gap: state cleanup would
    # drop the missing PRs and re-review them at the same SHA. Paginate,
    # with a sanity cap.
    _MAX_PRS = 200

    #: Why the last listing or connection test failed, for the control panel
    last_error: Optional[str] = None

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        """
        Wrap requests.request with retries.

        Rate limits are retried for every method, honouring Retry-After.
        Server errors and dropped connections are only retried for GET:
        repeating a POST could post a comment twice. Returns the last
        response so callers can check status codes like 404 themselves.
        """
        kwargs.setdefault("auth", getattr(self, "auth", None))
        kwargs.setdefault("headers", getattr(self, "headers", None))
        kwargs.setdefault("timeout", 15)
        is_get = method.upper() == "GET"

        for attempt in range(_MAX_RETRIES + 1):
            last = attempt == _MAX_RETRIES
            try:
                response = requests.request(method, url, **kwargs)
            except (requests.ConnectionError, requests.Timeout):
                if not is_get or last:
                    raise
                time.sleep(2 * (attempt + 1))
                continue

            if self._is_rate_limited(response):
                try:
                    wait = int(response.headers.get("Retry-After", ""))
                except (TypeError, ValueError):
                    wait = 5 * (attempt + 1)
                reason = "rate limited"
            elif is_get and response.status_code in (502, 503, 504):
                wait, reason = 2 * (attempt + 1), f"unavailable ({response.status_code})"
            else:
                return response
            if last:
                break
            wait = min(wait, _MAX_RETRY_AFTER_SECONDS)
            logger.warning(f"{self.name} {reason}, trying again in {wait}s")
            time.sleep(wait)

        logger.error(f"{self.name} still {reason} after {_MAX_RETRIES + 1} attempts")
        return response

    def _is_rate_limited(self, response: requests.Response) -> bool:
        """Override for providers with non-429 rate-limit signalling."""
        return response.status_code == 429

    def _get_json(self, url: str, **kwargs) -> Any:
        response = self._request("GET", url, **kwargs)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _text(response: requests.Response) -> str:
        """
        Source code is UTF-8. Left to itself, requests assumes Latin-1 when
        the host doesn't say, which turns å into Ã¥.
        """
        return response.content.decode("utf-8", "replace")

    def _download(self, url: str, **kwargs) -> Optional[bytes]:
        """Download a file into memory, or None if it fails or is too big."""
        try:
            response = self._request("GET", url, stream=True, timeout=120, **kwargs)
            response.raise_for_status()
            chunks, size = [], 0
            for chunk in response.iter_content(1 << 20):
                size += len(chunk)
                if size > _MAX_ARCHIVE_BYTES:
                    logger.warning(f"{self.name}: repository archive is too large, skipping it")
                    response.close()
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
        except requests.RequestException as e:
            logger.warning(f"{self.name}: could not download the repository archive: {self._explain(e)}")
            return None

    @staticmethod
    def _explain(e: Exception) -> str:
        """The host's own reason when it gave one. A bare 422 says nothing."""
        response = getattr(e, "response", None)
        if response is None:
            return str(e)
        return f"HTTP {response.status_code}: {response.text[:300]}"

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
    def get_pull_request_diff(self, repo_slug: str, pr_id: int) -> Optional[str]:
        """The unified diff of a pull request. "" if it is empty, None on errors."""

    @abstractmethod
    def get_changes_since(self, repo_slug: str, base_sha: str, head_sha: str) -> ChangesSince:
        """What was added to a branch after base_sha. Never raises."""

    @abstractmethod
    def get_branch_head(self, repo_slug: str, branch: str) -> Optional[str]:
        """The newest commit on a branch, or None if it can't be read."""

    @abstractmethod
    def download_archive(self, repo_slug: str, ref: str) -> Optional[bytes]:
        """The repository at a commit or branch as a ZIP file, or None."""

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
        old_path: Optional[str] = None,
        old_line: Optional[int] = None,
    ) -> bool:
        """
        Post an inline comment at a file/line in a pull request.

        commit_sha is the PR head commit; GitHub requires it. old_path and
        old_line say where the line was before the change, None for a new
        line; GitLab needs them for renamed files and unchanged lines.
        """

    @abstractmethod
    def approve_pull_request(self, repo_slug: str, pr_id: int) -> bool:
        """Approve a pull request."""
