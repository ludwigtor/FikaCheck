"""
Bitbucket Cloud provider (REST API v2.0).
"""

import os
from typing import Any, Dict, List, Optional

from loguru import logger
from requests.auth import HTTPBasicAuth

from src.models import PRInfo
from src.providers.base import ChangesSince, GitProvider, quote_path


class BitbucketProvider(GitProvider):
    """Git provider for Bitbucket Cloud."""

    name = "bitbucket"

    def __init__(self, config: Dict[str, Any]):
        bb_config = (config.get("git") or {}).get("bitbucket") or {}

        self.base_url = bb_config.get("base_url", "https://api.bitbucket.org/2.0").rstrip("/")
        self.workspace = os.getenv("BITBUCKET_WORKSPACE", bb_config.get("workspace", ""))
        if not self.workspace:
            raise ValueError(
                "Bitbucket workspace not set — add git.bitbucket.workspace to config.yaml "
                "or set BITBUCKET_WORKSPACE"
            )

        username = os.getenv("BITBUCKET_USERNAME", "")
        token = os.getenv("BITBUCKET_ACCESS_TOKEN")
        if not token:
            raise ValueError("BITBUCKET_ACCESS_TOKEN environment variable not set")

        self.auth = HTTPBasicAuth(username, token)
        # No fixed Content-Type: Bitbucket answers 400 to a request that
        # announces JSON but has no body, like the approve call.
        self.headers: Dict[str, str] = {}

        logger.info(f"Bitbucket provider initialized for workspace: {self.workspace}")

    # ------------------------------------------------------------------
    # Pull requests
    # ------------------------------------------------------------------

    def get_open_pull_requests(self, repo_slug: str) -> Optional[List[PRInfo]]:
        try:
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/pullrequests"
            params = {"q": 'state="OPEN"', "pagelen": 50}

            prs: List[PRInfo] = []
            while url and len(prs) < self._MAX_PRS:
                response = self._request("GET", url, params=params, timeout=10)
                response.raise_for_status()
                data = response.json()
                prs.extend(self._parse_pr_data(pr) for pr in data.get("values", []))
                url = data.get("next")
                params = None  # the next-URL already carries the query

            self.last_error = None
            return prs

        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"Error fetching PRs for {repo_slug}: {self.last_error}")
            return None  # None = API error; [] = genuinely no open PRs

    def get_pull_request_diff(self, repo_slug: str, pr_id: int) -> Optional[str]:
        try:
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/pullrequests/{pr_id}/diff"
            response = self._request("GET", url, timeout=30)
            response.raise_for_status()
            return self._text(response)
        except Exception as e:
            logger.error(f"Error fetching diff for PR #{pr_id}: {self._explain(e)}")
            return None

    def get_changes_since(self, repo_slug: str, base_sha: str, head_sha: str) -> ChangesSince:
        repo = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}"
        try:
            response = self._request("GET", f"{repo}/merge-base/{head_sha}..{base_sha}")
            # Pull requests may list a shortened hash
            found = response.json().get("hash", "") if response.ok else ""
            if not found or not found.startswith(base_sha):
                return ChangesSince("unknown")

            merged, url = False, f"{repo}/commits/{head_sha}"
            params: Optional[Dict[str, Any]] = {"exclude": base_sha, "pagelen": 100}
            for _ in range(5):
                data = self._get_json(url, params=params)
                merged = merged or any(len(c.get("parents") or []) > 1 for c in data.get("values", []))
                url, params = data.get("next"), None
                if not url:
                    break
            else:
                return ChangesSince("unknown")

            # Bitbucket's order is the reverse of `git diff`: new..old
            response = self._request(
                "GET", f"{repo}/diff/{head_sha}..{base_sha}", params={"topic": "false"}, timeout=30
            )
            response.raise_for_status()
            return ChangesSince("merged" if merged else "linear", self._text(response))
        except Exception as e:
            logger.warning(f"Could not compare commits in {repo_slug}: {self._explain(e)}")
            return ChangesSince("unknown")

    def get_branch_head(self, repo_slug: str, branch: str) -> Optional[str]:
        try:
            url = (
                f"{self.base_url}/repositories/{self.workspace}/{repo_slug}"
                f"/refs/branches/{quote_path(branch)}"
            )
            return self._get_json(url)["target"]["hash"]
        except Exception as e:
            logger.warning(f"Could not read branch {branch} in {repo_slug}: {self._explain(e)}")
            return None

    def download_archive(self, repo_slug: str, ref: str) -> Optional[bytes]:
        # Archives are served by the website, not by the API
        site = self.base_url.replace("://api.", "://").removesuffix("/2.0")
        return self._download(f"{site}/{self.workspace}/{repo_slug}/get/{quote_path(ref)}.zip")

    # ------------------------------------------------------------------
    # Repo-aware file access (used by agentic review and the indexer)
    # ------------------------------------------------------------------

    def get_file_content(self, repo_slug: str, file_path: str, ref: str = "HEAD") -> Optional[str]:
        try:
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/src/{ref}/{quote_path(file_path)}"
            response = self._request("GET", url, timeout=20)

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
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/src/{ref}/{path}"
            params = {"pagelen": 100}

            response = self._request("GET", url, params=params, timeout=15)

            if response.status_code == 404:
                logger.warning(f"Directory not found: {path}")
                return None

            response.raise_for_status()
            data = response.json()

            entries = self._parse_dir_entries(data)

            # Follow pagination for large directories
            next_url = data.get("next")
            while next_url:
                r = self._request("GET", next_url, timeout=15)
                r.raise_for_status()
                data = r.json()
                entries.extend(self._parse_dir_entries(data))
                next_url = data.get("next")

            return entries

        except Exception as e:
            logger.error(f"Error listing directory {dir_path}: {e}")
            return None

    @staticmethod
    def _parse_dir_entries(data: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": item.get("type", ""),
                "path": item.get("path", ""),
                "size": item.get("size"),
            }
            for item in data.get("values", [])
        ]

    # ------------------------------------------------------------------
    # Comments & approvals
    # ------------------------------------------------------------------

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
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/pullrequests/{pr_id}/comments"
            payload = {
                "content": {"raw": comment},
                "inline": {"path": file_path, "to": line_number},
            }
            response = self._request("POST", url, json=payload, timeout=10)
            response.raise_for_status()
            logger.debug(f"Posted inline comment to {file_path}:{line_number}")
            return True
        except Exception as e:
            logger.warning(f"Inline comment not accepted: {self._explain(e)}")
            return False

    def post_comment(self, repo_slug: str, pr_id: int, comment: str) -> bool:
        try:
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/pullrequests/{pr_id}/comments"
            payload = {"content": {"raw": comment}}
            response = self._request("POST", url, json=payload, timeout=10)
            response.raise_for_status()
            logger.debug(f"Posted comment to PR #{pr_id}")
            return True
        except Exception as e:
            logger.error(f"Error posting comment: {self._explain(e)}")
            return False

    def approve_pull_request(self, repo_slug: str, pr_id: int) -> bool:
        try:
            url = f"{self.base_url}/repositories/{self.workspace}/{repo_slug}/pullrequests/{pr_id}/approve"
            response = self._request("POST", url, timeout=10)
            response.raise_for_status()
            logger.info(f"Approved PR #{pr_id} in {repo_slug}")
            return True
        except Exception as e:
            logger.error(f"Error approving PR #{pr_id}: {self._explain(e)}")
            return False

    def test_connection(self) -> bool:
        try:
            url = f"{self.base_url}/workspaces/{self.workspace}"
            response = self._request("GET", url, timeout=5)
            response.raise_for_status()
            workspace_data = response.json()
            logger.info(
                f"Bitbucket connection successful. Workspace: {workspace_data.get('name', self.workspace)}"
            )
            return True
        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"Bitbucket connection test failed: {self.last_error}")
            return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_pr_data(self, data: Dict[str, Any]) -> PRInfo:
        # Bitbucket's native Jira integration exposes linked issues as a
        # PR property — pick those up when present. Keys found in the
        # title/branch/description are extracted later by the ticket provider.
        ticket_keys = []
        properties = data.get("properties", {})
        for issue in properties.get("issues", []):
            if "key" in issue:
                ticket_keys.append(issue["key"])

        state = data["state"]
        if data.get("draft"):
            state = "DRAFT"

        return PRInfo(
            id=data["id"],
            title=data.get("title", "") or "",
            description=data.get("description", "") or "",
            author=(data.get("author") or {}).get("display_name", "unknown"),
            source_branch=data.get("source", {}).get("branch", {}).get("name", ""),
            source_commit=data.get("source", {}).get("commit", {}).get("hash", ""),
            destination_branch=data.get("destination", {}).get("branch", {}).get("name", ""),
            state=state,
            created_on=data["created_on"],
            updated_on=data["updated_on"],
            version=data.get("version", 0),
            ticket_keys=ticket_keys,
        )
