"""
GitHub provider (REST API v3 / api.github.com).

Works with github.com and GitHub Enterprise (set git.github.base_url).
Repo slugs can be either "owner/repo" or just "repo" when a default
owner is configured under git.github.owner.
"""

import os
from typing import Any, Dict, List, Optional

import requests
from loguru import logger

from src.diffs import build_file_diff
from src.models import PRInfo
from src.providers.base import ChangesSince, GitProvider, quote_path

#: GitHub lists no more files than this for one pull request
MAX_LISTED_FILES = 3000


class GitHubProvider(GitProvider):
    """Git provider for GitHub."""

    name = "github"

    def __init__(self, config: Dict[str, Any]):
        gh_config = (config.get("git") or {}).get("github") or {}

        self.base_url = gh_config.get("base_url", "https://api.github.com").rstrip("/")
        self.owner = os.getenv("GITHUB_OWNER", gh_config.get("owner", ""))

        token = os.getenv("GITHUB_TOKEN")
        if not token:
            raise ValueError("GITHUB_TOKEN environment variable not set")

        self.auth = None  # token goes in the Authorization header instead
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        logger.info(
            "GitHub provider initialized"
            + (f" (default owner: {self.owner})" if self.owner else "")
        )

    def _is_rate_limited(self, response: requests.Response) -> bool:
        # GitHub signals primary rate limits as 403/429 with
        # X-RateLimit-Remaining: 0, secondary limits with Retry-After.
        if response.status_code == 429:
            return True
        if response.status_code == 403:
            if response.headers.get("X-RateLimit-Remaining") == "0":
                return True
            if "Retry-After" in response.headers:
                return True
        return False

    def _repo_path(self, repo_slug: str) -> str:
        """Resolve a config slug to 'owner/repo'."""
        if "/" in repo_slug:
            return repo_slug
        if not self.owner:
            raise ValueError(
                f"Repo slug '{repo_slug}' has no owner — use 'owner/repo' in config.yaml "
                "or set git.github.owner"
            )
        return f"{self.owner}/{repo_slug}"

    # ------------------------------------------------------------------
    # Pull requests
    # ------------------------------------------------------------------

    def get_open_pull_requests(self, repo_slug: str) -> Optional[List[PRInfo]]:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/pulls"
            params = {"state": "open", "per_page": 100}

            prs: List[PRInfo] = []
            while url and len(prs) < self._MAX_PRS:
                response = self._request("GET", url, params=params, timeout=10)
                response.raise_for_status()
                prs.extend(self._parse_pr_data(pr) for pr in response.json())
                url = response.links.get("next", {}).get("url")
                params = None  # the next-URL already carries the query

            self.last_error = None
            return prs

        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"Error fetching PRs for {repo_slug}: {self.last_error}")
            return None  # None = API error; [] = genuinely no open PRs

    def get_pull_request_diff(self, repo_slug: str, pr_id: int) -> Optional[str]:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/pulls/{pr_id}"
            headers = {**self.headers, "Accept": "application/vnd.github.diff"}
            response = self._request("GET", url, headers=headers, timeout=30)
            if response.status_code == 406:  # over GitHub's limit for one diff
                return self._diff_from_file_list(f"{url}/files")
            response.raise_for_status()
            return self._text(response)
        except Exception as e:
            logger.error(f"Error fetching diff for PR #{pr_id}: {self._explain(e)}")
            return None

    def _diff_from_file_list(self, url: str) -> str:
        """Put a very large diff together file by file."""
        chunks: List[str] = []
        params: Optional[Dict[str, Any]] = {"per_page": 100}
        while url:
            response = self._request("GET", url, params=params, timeout=30)
            response.raise_for_status()
            for item in response.json():
                patch = item.get("patch")
                chunks.append(build_file_diff(
                    item.get("previous_filename") or item["filename"], item["filename"], patch or "",
                    # No patch despite changed lines: too large for GitHub to show
                    omitted=patch is None and bool(item.get("changes")),
                ))
            url = response.links.get("next", {}).get("url")
            params = None
        if len(chunks) >= MAX_LISTED_FILES:
            # There may be more. Named as a file that is missing, so that the
            # pull request doesn't pass for fully reviewed.
            rest = f"everything after the first {MAX_LISTED_FILES} files"
            chunks.append(build_file_diff(rest, rest, "", omitted=True))
        return "".join(chunks)

    def get_changes_since(self, repo_slug: str, base_sha: str, head_sha: str) -> ChangesSince:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/compare/{base_sha}...{head_sha}"
            response = self._request("GET", url, timeout=30)
            if response.status_code == 404:
                return ChangesSince("unknown")
            response.raise_for_status()
            data = response.json()
            commits = data.get("commits") or []
            # "ahead" means the old commit is still part of the branch
            if data.get("status") != "ahead" or data.get("total_commits") != len(commits):
                return ChangesSince("unknown")
            merged = any(len(c.get("parents") or []) > 1 for c in commits)

            headers = {**self.headers, "Accept": "application/vnd.github.diff"}
            response = self._request("GET", url, headers=headers, timeout=30)
            response.raise_for_status()
            return ChangesSince("merged" if merged else "linear", self._text(response))
        except Exception as e:
            logger.warning(f"Could not compare commits in {repo_slug}: {self._explain(e)}")
            return ChangesSince("unknown")

    def get_branch_head(self, repo_slug: str, branch: str) -> Optional[str]:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/commits/{quote_path(branch)}"
            return self._get_json(url)["sha"]
        except Exception as e:
            logger.warning(f"Could not read branch {branch} in {repo_slug}: {self._explain(e)}")
            return None

    def download_archive(self, repo_slug: str, ref: str) -> Optional[bytes]:
        return self._download(
            f"{self.base_url}/repos/{self._repo_path(repo_slug)}/zipball/{quote_path(ref)}"
        )

    # ------------------------------------------------------------------
    # Repo-aware file access (used by agentic review and the indexer)
    # ------------------------------------------------------------------

    def get_file_content(self, repo_slug: str, file_path: str, ref: str = "HEAD") -> Optional[str]:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/contents/{quote_path(file_path)}"
            headers = {**self.headers, "Accept": "application/vnd.github.raw+json"}
            params = {"ref": ref} if ref and ref != "HEAD" else {}
            response = self._request("GET", url, headers=headers, params=params, timeout=20)

            if response.status_code == 404:
                logger.warning(f"File not found: {file_path}")
                return None

            response.raise_for_status()
            return self._text(response)

        except Exception as e:
            logger.error(f"Error fetching file {file_path}: {e}")
            return None

    def list_directory(
        self, repo_slug: str, dir_path: str = "", ref: str = "HEAD"
    ) -> Optional[List[Dict[str, Any]]]:
        try:
            path = quote_path(dir_path)
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/contents/{path}"
            params = {"ref": ref} if ref and ref != "HEAD" else {}

            response = self._request("GET", url, params=params, timeout=15)

            if response.status_code == 404:
                logger.warning(f"Directory not found: {path}")
                return None

            response.raise_for_status()
            data = response.json()

            if isinstance(data, dict):
                # Path pointed at a file, not a directory
                return None

            type_map = {"file": "commit_file", "dir": "commit_directory"}
            return [
                {
                    "type": type_map.get(item.get("type", ""), item.get("type", "")),
                    "path": item.get("path", ""),
                    "size": item.get("size"),
                }
                for item in data
            ]

        except Exception as e:
            logger.error(f"Error listing directory {dir_path}: {e}")
            return None

    # ------------------------------------------------------------------
    # Comments & approvals
    # ------------------------------------------------------------------

    def post_comment(self, repo_slug: str, pr_id: int, comment: str) -> bool:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/issues/{pr_id}/comments"
            response = self._request("POST", url, json={"body": comment}, timeout=10)
            response.raise_for_status()
            logger.debug(f"Posted comment to PR #{pr_id}")
            return True
        except Exception as e:
            logger.error(f"Error posting comment: {self._explain(e)}")
            return False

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
        try:
            repo_path = self._repo_path(repo_slug)

            # GitHub requires the commit the comment anchors to
            if not commit_sha:
                pr_url = f"{self.base_url}/repos/{repo_path}/pulls/{pr_id}"
                pr_resp = self._request("GET", pr_url, timeout=10)
                pr_resp.raise_for_status()
                commit_sha = pr_resp.json()["head"]["sha"]

            url = f"{self.base_url}/repos/{repo_path}/pulls/{pr_id}/comments"
            payload = {
                "body": comment,
                "commit_id": commit_sha,
                "path": file_path,
                "line": line_number,
                "side": "RIGHT",
            }
            response = self._request("POST", url, json=payload, timeout=10)
            response.raise_for_status()
            logger.debug(f"Posted inline comment to {file_path}:{line_number}")
            return True
        except Exception as e:
            logger.warning(f"Inline comment not accepted: {self._explain(e)}")
            return False

    def approve_pull_request(self, repo_slug: str, pr_id: int) -> bool:
        try:
            url = f"{self.base_url}/repos/{self._repo_path(repo_slug)}/pulls/{pr_id}/reviews"
            response = self._request("POST", url, json={"event": "APPROVE"}, timeout=10)
            response.raise_for_status()
            logger.info(f"Approved PR #{pr_id} in {repo_slug}")
            return True
        except Exception as e:
            # Usually a 422 because the token belongs to the PR author
            logger.error(f"Error approving PR #{pr_id}: {self._explain(e)}")
            return False

    def test_connection(self) -> bool:
        try:
            response = self._request("GET", f"{self.base_url}/user", timeout=5)
            response.raise_for_status()
            login = response.json().get("login", "?")
            logger.info(f"GitHub connection successful. Authenticated as: {login}")
            return True
        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"GitHub connection test failed: {self.last_error}")
            return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_pr_data(data: Dict[str, Any]) -> PRInfo:
        return PRInfo(
            id=data["number"],
            title=data.get("title", "") or "",
            description=data.get("body", "") or "",
            author=(data.get("user") or {}).get("login", "unknown"),
            source_branch=(data.get("head") or {}).get("ref", ""),
            source_commit=(data.get("head") or {}).get("sha", ""),
            destination_branch=(data.get("base") or {}).get("ref", ""),
            state="DRAFT" if data.get("draft") else "OPEN",
            created_on=data.get("created_at", ""),
            updated_on=data.get("updated_at", ""),
            version=0,
            ticket_keys=[],
        )
