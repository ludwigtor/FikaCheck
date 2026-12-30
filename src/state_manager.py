"""
Remembers which pull requests have been handled, and at which commit.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from src.jsonio import atomic_write_json
from src.times import now_text


class StateManager:
    """
    One entry per open pull request:

    head_sha      the commit this entry is about
    status        "success", "skipped" (nothing to review), "failed", or
                  "seen" (was open before FikaCheck knew the repository)
    baseline_sha  the newest commit whose code has actually been reviewed.
                  A failed review keeps the older baseline, so the next one
                  covers what it missed.
    left_out      changed files the reviews up to baseline_sha had no room for
    engine        model and settings used. A failed review is tried again when
                  they change.
    approvable    no blocking findings so far, in this or earlier reviews
    """

    def __init__(self, state_file: str, read_only: bool = False):
        self.state_file = Path(state_file)
        self.read_only = read_only
        self.state: Dict[str, Dict[int, dict]] = {}
        self._load()

    def _load(self) -> None:
        if not self.state_file.exists():
            logger.info("No review history yet, starting fresh")
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.state = {
                slug: {int(pr_id): entry for pr_id, entry in prs.items()} for slug, prs in data.items()
            }
        except (OSError, ValueError, AttributeError) as e:
            logger.error(f"Could not read {self.state_file}: {e}")
            if not self.read_only:
                backup = self.state_file.with_suffix(".unreadable.json")
                self.state_file.replace(backup)
                logger.error(f"Moved it to {backup} and started fresh")

    def save(self) -> None:
        if self.read_only:
            return
        try:
            atomic_write_json(self.state_file, {
                slug: {str(pr_id): entry for pr_id, entry in prs.items()}
                for slug, prs in self.state.items()
            })
        except OSError as e:
            logger.error(f"Could not save review history: {e}")

    def get(self, slug: str, pr_id: int) -> Optional[Dict[str, Any]]:
        return self.state.get(slug, {}).get(pr_id)

    def is_handled(self, slug: str, pr_id: int, head_sha: str, engine: str = "") -> bool:
        """
        Whether this commit needs no further work.

        Tracked by commit, so new commits get a review while edits to the
        title or description don't.
        """
        entry = self.get(slug, pr_id)
        if not entry or entry.get("head_sha") != head_sha:
            return False
        if entry.get("status") == "failed" and engine and entry.get("engine") != engine:
            return False
        return True

    def baseline(self, slug: str, pr_id: int) -> Optional[str]:
        """The newest reviewed commit, or None if there is nothing to build on."""
        entry = self.get(slug, pr_id)
        if not entry:
            return None
        if "baseline_sha" in entry:
            return entry["baseline_sha"]
        # Entries from earlier versions
        if entry.get("status") == "success" and not entry.get("bootstrap"):
            return entry.get("head_sha")
        return None

    def record(
        self,
        slug: str,
        pr_id: int,
        head_sha: str,
        status: str,
        comment_count: int = 0,
        ticket_keys: Optional[List[str]] = None,
        error: Optional[str] = None,
        engine: str = "",
        approvable: bool = False,
        left_out: Optional[List[str]] = None,
    ) -> None:
        reviewed = status in ("success", "skipped")
        earlier = self.get(slug, pr_id) or {}
        self.state.setdefault(slug, {})[pr_id] = {
            "pr_id": pr_id,
            "head_sha": head_sha,
            "status": status,
            "baseline_sha": head_sha if reviewed else self.baseline(slug, pr_id),
            "left_out": (left_out if reviewed else earlier.get("left_out")) or [],
            "reviewed_at": now_text(),
            "ticket_keys": ticket_keys or [],
            "comment_count": comment_count,
            "error_message": error,
            "engine": engine,
            "approvable": approvable,
        }
        self.save()
        logger.info(f"Recorded PR #{pr_id} at {head_sha[:7]} in {slug} as {status}")

    def forget_closed(self, slug: str, open_pr_ids: List[int]) -> None:
        """Remove closed and merged pull requests, to keep the file small."""
        entries = self.state.get(slug, {})
        closed = [pr_id for pr_id in entries if pr_id not in open_pr_ids]
        for pr_id in closed:
            del entries[pr_id]
        if closed:
            logger.info(f"Forgot {len(closed)} closed PRs in {slug}")
            self.save()

    def knows_repo(self, slug: str) -> bool:
        return slug in self.state

    def mark_all_seen(self, slug: str, open_prs: list) -> None:
        """
        Note a new repository's open pull requests without reviewing them,
        so that adding a busy repository doesn't flood it with comments.
        """
        entries = self.state.setdefault(slug, {})
        for pr in open_prs:
            entries[pr.id] = {
                "pr_id": pr.id,
                "head_sha": pr.source_commit,
                "status": "seen",
                "baseline_sha": None,
                "reviewed_at": now_text(),
                "comment_count": 0,
            }
        self.save()
        logger.info(
            f"First time seeing {slug}: {len(open_prs)} open PRs noted without review. "
            "New PRs and new commits will be reviewed."
        )
