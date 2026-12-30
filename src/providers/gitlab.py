"""
GitLab provider (REST API v4).

Works with gitlab.com and self-managed GitLab (set git.gitlab.base_url).
Repo slugs are project paths like "group/project" (subgroups work too:
"group/subgroup/project"); a bare "project" resolves against
git.gitlab.namespace. Merge requests are addressed by their iid.
"""

import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from loguru import logger

from src.diffs import build_file_diff
from src.models import PRInfo
from src.providers.base import ChangesSince, GitProvider


class GitLabProvider(GitProvider):
    """Git provider for GitLab."""

    name = "gitlab"

    def __init__(self, config: Dict[str, Any]):
        gl_config = (config.get("git") or {}).get("gitlab") or {}

        base = gl_config.get("base_url", "https://gitlab.com").rstrip("/")
        self.base_url = f"{base}/api/v4"
        self.namespace = os.getenv("GITLAB_NAMESPACE", gl_config.get("namespace", ""))

        token = os.getenv("GITLAB_TOKEN")
        if not token:
            raise ValueError("GITLAB_TOKEN environment variable not set")

        self.auth = None  # token goes in the PRIVATE-TOKEN header instead
        self.headers = {"PRIVATE-TOKEN": token}

        # diff_refs per (repo, mr, head_sha) — required for positioned
        # (inline) comments. Keyed on the head SHA so a new push refreshes it.
        self._diff_refs_cache: Dict[tuple, dict] = {}

        logger.info(
            "GitLab provider initialized"
            + (f" (default namespace: {self.namespace})" if self.namespace else "")
        )

    def _project_path(self, repo_slug: str) -> str:
        """Resolve a config slug to a URL-encoded project path."""
        if "/" in repo_slug:
            path = repo_slug
        elif self.namespace:
            path = f"{self.namespace}/{repo_slug}"
        else:
            raise ValueError(
                f"Repo slug '{repo_slug}' has no namespace — use 'group/project' in "
                "config.yaml or set git.gitlab.namespace"
            )
        return quote(path, safe="")

    # ------------------------------------------------------------------
    # Merge requests
    # ------------------------------------------------------------------

    def get_open_pull_requests(self, repo_slug: str) -> Optional[List[PRInfo]]:
        try:
            url = f"{self.base_url}/projects/{self._project_path(repo_slug)}/merge_requests"
            params = {"state": "opened", "per_page": 100}

            prs: List[PRInfo] = []
            while url and len(prs) < self._MAX_PRS:
                response = self._request("GET", url, params=params, timeout=10)
                response.raise_for_status()
                prs.extend(self._parse_mr_data(mr) for mr in response.json())
                url = response.links.get("next", {}).get("url")
                params = None  # the next-URL already carries the query

            self.last_error = None
            return prs

        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"Error fetching PRs for {repo_slug}: {self.last_error}")
            return None  # None = API error; [] = genuinely no open PRs

    def get_pull_request_diff(self, repo_slug: str, pr_id: int) -> Optional[str]:
        """
        GitLab serves the diff per file without git headers — rebuild a
        git-style unified diff so the rest of the pipeline (diff stats,
        hallucination filter, ignore patterns) can parse it.
        """
        try:
            project = self._project_path(repo_slug)
            url = f"{self.base_url}/projects/{project}/merge_requests/{pr_id}/diffs"
            params = {"per_page": 100}

            chunks: List[str] = []
            while url:
                response = self._request("GET", url, params=params, timeout=30)
                response.raise_for_status()
                for file_diff in response.json():
                    chunks.append(self._format_file_diff(file_diff))
                url = response.links.get("next", {}).get("url")
                params = None

            return "".join(chunks)
        except Exception as e:
            logger.error(f"Error fetching diff for PR #{pr_id}: {self._explain(e)}")
            return None

    @staticmethod
    def _format_file_diff(item: Dict[str, Any]) -> str:
        body = item.get("diff") or ""
        return build_file_diff(
            item.get("old_path", ""), item.get("new_path", ""), body,
            omitted=not body and bool(item.get("too_large") or item.get("collapsed")),
        )

    def get_changes_since(self, repo_slug: str, base_sha: str, head_sha: str) -> ChangesSince:
        try:
            repository = f"{self.base_url}/projects/{self._project_path(repo_slug)}/repository"
            response = self._request(
                "GET", f"{repository}/merge_base", params={"refs[]": [base_sha, head_sha]}
            )
            # The old commit is still part of the branch if it is where the two meet
            if response.status_code in (400, 404) or response.json().get("id") != base_sha:
                return ChangesSince("unknown")
            data = self._get_json(
                f"{repository}/compare",
                params={"from": base_sha, "to": head_sha, "straight": "true"},
                timeout=30,
            )
            if data.get("compare_timeout"):
                return ChangesSince("unknown")
            merged = any(len(c.get("parent_ids") or []) > 1 for c in data.get("commits") or [])
            diff = "".join(self._format_file_diff(item) for item in data.get("diffs") or [])
            return ChangesSince("merged" if merged else "linear", diff)
        except Exception as e:
            logger.warning(f"Could not compare commits in {repo_slug}: {self._explain(e)}")
            return ChangesSince("unknown")

    def get_branch_head(self, repo_slug: str, branch: str) -> Optional[str]:
        try:
            project = self._project_path(repo_slug)
            url = f"{self.base_url}/projects/{project}/repository/branches/{quote(branch, safe='')}"
            return self._get_json(url)["commit"]["id"]
        except Exception as e:
            logger.warning(f"Could not read branch {branch} in {repo_slug}: {self._explain(e)}")
            return None

    def download_archive(self, repo_slug: str, ref: str) -> Optional[bytes]:
        url = f"{self.base_url}/projects/{self._project_path(repo_slug)}/repository/archive.zip"
        return self._download(url, params={"sha": ref})

    # ------------------------------------------------------------------
    # Repo-aware file access (used by agentic review and the indexer)
    # ------------------------------------------------------------------

    def get_file_content(self, repo_slug: str, file_path: str, ref: str = "HEAD") -> Optional[str]:
        try:
            project = self._project_path(repo_slug)
            encoded = quote(file_path, safe="")
            url = f"{self.base_url}/projects/{project}/repository/files/{encoded}/raw"
            params = {"ref": ref} if ref and ref != "HEAD" else {}
            response = self._request("GET", url, params=params, timeout=20)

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
            project = self._project_path(repo_slug)
            url = f"{self.base_url}/projects/{project}/repository/tree"
            params: Optional[Dict[str, Any]] = {"per_page": 100}
            if dir_path:
                params["path"] = dir_path.rstrip("/")
            if ref and ref != "HEAD":
                params["ref"] = ref

            entries: List[Dict[str, Any]] = []
            type_map = {"blob": "commit_file", "tree": "commit_directory"}
            while url:
                response = self._request("GET", url, params=params, timeout=15)
                if response.status_code == 404:
                    logger.warning(f"Directory not found: {dir_path}")
                    return None
                response.raise_for_status()
                for item in response.json():
                    entries.append({
                        "type": type_map.get(item.get("type", ""), item.get("type", "")),
                        "path": item.get("path", ""),
                        # The tree API doesn't report blob sizes — the
                        # indexer treats None as "size unknown, index it"
                        "size": None,
                    })
                url = response.links.get("next", {}).get("url")
                params = None

            return entries

        except Exception as e:
            logger.error(f"Error listing directory {dir_path}: {e}")
            return None

    # ------------------------------------------------------------------
    # Comments & approvals
    # ------------------------------------------------------------------

    def post_comment(self, repo_slug: str, pr_id: int, comment: str) -> bool:
        try:
            project = self._project_path(repo_slug)
            url = f"{self.base_url}/projects/{project}/merge_requests/{pr_id}/notes"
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
            project = self._project_path(repo_slug)
            refs = self._get_diff_refs(project, repo_slug, pr_id, commit_sha)

            url = f"{self.base_url}/projects/{project}/merge_requests/{pr_id}/discussions"
            position = {
                "position_type": "text",
                "base_sha": refs["base_sha"],
                "head_sha": refs["head_sha"],
                "start_sha": refs["start_sha"],
                "new_path": file_path,
                "old_path": old_path or file_path,
                "new_line": line_number,
            }
            if old_line:  # an unchanged line exists on both sides
                position["old_line"] = old_line
            payload = {"body": comment, "position": position}
            response = self._request("POST", url, json=payload, timeout=10)
            # 400 = position not in the diff — caller falls back to a note
            response.raise_for_status()
            logger.debug(f"Posted inline comment to {file_path}:{line_number}")
            return True
        except Exception as e:
            logger.warning(f"Inline comment not accepted: {self._explain(e)}")
            return False

    def _get_diff_refs(
        self, project: str, repo_slug: str, pr_id: int, commit_sha: Optional[str]
    ) -> dict:
        """Fetch (and cache) the MR's diff_refs, required for positions."""
        key = (repo_slug, pr_id, commit_sha)
        if key not in self._diff_refs_cache:
            url = f"{self.base_url}/projects/{project}/merge_requests/{pr_id}"
            response = self._request("GET", url, timeout=10)
            response.raise_for_status()
            self._diff_refs_cache[key] = response.json()["diff_refs"]
        return self._diff_refs_cache[key]

    def approve_pull_request(self, repo_slug: str, pr_id: int) -> bool:
        try:
            project = self._project_path(repo_slug)
            url = f"{self.base_url}/projects/{project}/merge_requests/{pr_id}/approve"
            response = self._request("POST", url, timeout=10)
            response.raise_for_status()
            logger.info(f"Approved PR #{pr_id} in {repo_slug}")
            return True
        except Exception as e:
            logger.error(f"Error approving PR #{pr_id}: {self._explain(e)}")
            return False

    def test_connection(self) -> bool:
        try:
            response = self._request("GET", f"{self.base_url}/user", timeout=5)
            response.raise_for_status()
            username = response.json().get("username", "?")
            logger.info(f"GitLab connection successful. Authenticated as: {username}")
            return True
        except Exception as e:
            self.last_error = self._explain(e)
            logger.error(f"GitLab connection test failed: {self.last_error}")
            return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_mr_data(data: Dict[str, Any]) -> PRInfo:
        return PRInfo(
            id=data["iid"],
            title=data.get("title", "") or "",
            description=data.get("description", "") or "",
            author=(data.get("author") or {}).get("username", "unknown"),
            source_branch=data.get("source_branch", ""),
            source_commit=data.get("sha", "") or "",
            destination_branch=data.get("target_branch", ""),
            state="DRAFT" if (data.get("draft") or data.get("work_in_progress")) else "OPEN",
            created_on=data.get("created_at", ""),
            updated_on=data.get("updated_at", ""),
            version=0,
            ticket_keys=[],
        )
