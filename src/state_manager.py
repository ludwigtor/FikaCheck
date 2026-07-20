"""
State Manager
Tracks which PRs have been reviewed (per commit SHA) to avoid duplicate reviews.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List

from loguru import logger

from src.jsonio import atomic_write_json


class StateManager:
    """Manages state of reviewed PRs"""

    def __init__(self, state_file: str):
        self.state_file = Path(state_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)

        self.state: Dict[str, Dict[int, dict]] = {}
        self.load_state()

    def load_state(self):
        """Load state from file"""
        if self.state_file.exists():
            try:
                with open(self.state_file, "r") as f:
                    data = json.load(f)

                # JSON keys are strings; convert pr_id back to int for in-memory use
                for repo_slug, prs in data.items():
                    self.state[repo_slug] = {
                        int(pr_id_str): pr_data for pr_id_str, pr_data in prs.items()
                    }

                logger.info(f"Loaded state from {self.state_file}")

            except Exception as e:
                logger.error(f"Error loading state: {e}")
                self.state = {}
        else:
            logger.info("No existing state file, starting fresh")
            self.state = {}

    def save_state(self):
        """Save state to file"""
        try:
            data = {
                repo_slug: {str(pr_id): entry for pr_id, entry in prs.items()}
                for repo_slug, prs in self.state.items()
            }

            atomic_write_json(self.state_file, data)

            logger.debug(f"Saved state to {self.state_file}")

        except Exception as e:
            logger.error(f"Error saving state: {e}")

    def is_reviewed(self, repo_slug: str, pr_id: int, head_sha: str) -> bool:
        """
        Check if PR has been reviewed at this commit SHA.

        SHA-based tracking ensures:
        - Re-review when new commits are pushed
        - Skip when only comments/metadata changed
        - No duplicate reviews
        """
        entry = self.state.get(repo_slug, {}).get(pr_id)
        if not entry:
            return False
        return entry.get("head_sha") == head_sha

    def mark_reviewed(
        self,
        repo_slug: str,
        pr_id: int,
        head_sha: str,
        ticket_keys: list = None,
        comment_count: int = 0,
        bootstrap: bool = False,
        status: str = "success",
        error_message: str = None,
    ):
        """
        Mark PR as reviewed at a specific commit SHA.

        Args:
            bootstrap: True when marking existing PRs as seen without reviewing
            status: "success", "failed", or "skipped" (e.g. PR too large)
            error_message: Failure summary when status != "success"
        """
        if repo_slug not in self.state:
            self.state[repo_slug] = {}

        self.state[repo_slug][pr_id] = {
            "pr_id": pr_id,
            "head_sha": head_sha,
            "reviewed_at": datetime.now().isoformat(),
            "ticket_keys": ticket_keys or [],
            "comment_count": comment_count,
            "bootstrap": bootstrap,
            "status": status,
            "error_message": error_message,
        }

        self.save_state()

        if bootstrap:
            logger.info(f"Bootstrapped PR #{pr_id} at SHA {head_sha[:7]} in {repo_slug}")
        else:
            label = "reviewed" if status == "success" else f"reviewed ({status})"
            logger.info(f"Marked PR #{pr_id} at SHA {head_sha[:7]} in {repo_slug} as {label}")

    def cleanup_old_prs(self, repo_slug: str, open_pr_ids: List[int]):
        """Remove closed/merged PRs from state to keep file size manageable"""
        if repo_slug not in self.state:
            return

        closed_prs = [
            pr_id for pr_id in self.state[repo_slug].keys()
            if pr_id not in open_pr_ids
        ]

        if closed_prs:
            logger.info(f"Cleaning up {len(closed_prs)} closed PRs from state in {repo_slug}")
            for pr_id in closed_prs:
                del self.state[repo_slug][pr_id]
            self.save_state()

    def get_stats(self) -> Dict[str, int]:
        """Get statistics about reviewed PRs"""
        total_prs = sum(len(prs) for prs in self.state.values())
        total_comments = sum(
            pr.get("comment_count", 0)
            for prs in self.state.values()
            for pr in prs.values()
        )

        return {
            "total_prs_reviewed": total_prs,
            "total_comments_posted": total_comments,
            "repositories": len(self.state),
        }

    def has_repo(self, repo_slug: str) -> bool:
        """True if this repo has been seen before (bootstrapped or reviewed)."""
        return repo_slug in self.state

    def bootstrap_repo_from_prs(self, repo_slug: str, open_prs: list):
        """
        Mark a repo's currently open PRs as "seen" WITHOUT posting reviews.

        Runs the first time a repo is encountered — on a fresh install and
        whenever a repo is added later via the control panel — so enabling
        FikaCheck on a busy repo never floods its existing PRs with comments.
        Only new PRs (or new commits) are reviewed after that.
        """
        logger.info(
            f"BOOTSTRAP: first time seeing {repo_slug} — marking "
            f"{len(open_prs)} open PRs as seen without reviewing"
        )

        # Create the repo key even when there are no open PRs, so the
        # bootstrap doesn't re-run every cycle
        self.state.setdefault(repo_slug, {})

        for pr in open_prs:
            self.mark_reviewed(
                repo_slug=repo_slug,
                pr_id=pr.id,
                head_sha=pr.source_commit,
                ticket_keys=pr.ticket_keys,
                comment_count=0,
                bootstrap=True,
            )

        self.save_state()
        logger.info(f"Bootstrap of {repo_slug} complete — only new PRs/commits will be reviewed")
