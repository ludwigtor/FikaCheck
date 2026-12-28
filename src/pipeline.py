"""What happens to one pull request, from new commit to posted review."""

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger

from src.ai_reviewer import AIReviewer
from src.comments import detached_comment, inline_comment, summary_comment
from src.config import ai_settings
from src.diffs import matches_ignore_pattern, parse_diff
from src.metrics import Metrics
from src.models import PRInfo, ReviewResult, Ticket
from src.scope import decide_scope
from src.state_manager import StateManager
from src.status_board import StatusBoard
from src.tickets import extract_ticket_keys

#: How many polls a review may fail on temporary errors before it's given up
MAX_ATTEMPTS = 3


class StopReviewing(Exception):
    """No further reviews this time around. The reason is on the status board."""


def review_key(slug: str, pr_id) -> str:
    """One pull request's place on the status board, so that another one's success doesn't clear it."""
    return f"review:{slug}#{pr_id}"


class ReviewPipeline:
    def __init__(
        self,
        config: Dict[str, Any],
        reviewer: AIReviewer,
        state: StateManager,
        metrics: Metrics,
        board: StatusBoard,
        ticket_provider=None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.reviewer = reviewer
        self.state = state
        self.metrics = metrics
        self.board = board
        self.ticket_provider = ticket_provider
        self.clock = clock
        self._attempts: Dict[Tuple, int] = {}
        self._first_seen: Dict[Tuple[str, int], Tuple[str, float]] = {}

    @property
    def engine(self) -> str:
        """The model, and the settings that decide whether a review gets through."""
        ai, rules = ai_settings(self.config), self.config["review"]
        return (
            f"{self.reviewer.backend.name}/{self.reviewer.backend.model} {ai.effort} {ai.max_output_tokens} "
            f"{ai.max_steps} {rules['max_prompt_tokens']} {rules['max_file_tokens']}"
        )

    def process(self, provider, pr: PRInfo, repo: Dict[str, Any]) -> Optional[ReviewResult]:
        """
        Review a pull request if it needs it. Returns the result, or None if
        there was nothing to do or it has to wait.

        Raises StopReviewing when no other review would fare any better.
        """
        slug = repo["slug"]
        if self.state.is_handled(slug, pr.id, pr.source_commit, self.engine):
            return None
        if self._still_settling(slug, pr):
            return None

        limit = self.config["polling"].get("max_reviews_per_hour")
        if limit is not None and self.metrics.reviews_in_last_hour() >= int(limit):
            # Not marked as handled, so it is picked up when there is room
            reason = f"The limit of {int(limit)} reviews per hour is reached. Reviews continue shortly."
            self.board.report("limit", reason)
            raise StopReviewing(reason)
        self.board.clear("limit")

        logger.info(f"PR #{pr.id} in {slug}: {pr.title}")
        diff = provider.get_pull_request_diff(slug, pr.id)
        if diff is None:
            return None  # already logged, tried again at the next poll

        ignore = self.config["review"]["ignore_files"]
        files = [f for f in parse_diff(diff) if not matches_ignore_pattern(f.path, ignore)]
        earlier = self.state.get(slug, pr.id) or {}
        baseline = self.state.baseline(slug, pr.id) if self.config["review"]["incremental"] else None
        scope = decide_scope(
            provider, slug, files, baseline, pr.source_commit, earlier.get("left_out") or []
        )
        if not scope.files:
            logger.info(f"PR #{pr.id} has no changes to review")
            self.board.clear(review_key(slug, pr.id))
            self._record(slug, pr, "skipped", approvable=bool(earlier.get("approvable")))
            return None

        pr.ticket_keys = extract_ticket_keys(pr, repo.get("ticket_project"))
        result = self.reviewer.review(
            pr, scope.files, repo, provider, self._fetch_tickets(pr), scope.note
        )
        if result.status == "failed":
            self._handle_failure(slug, pr, result)
            return result

        self.board.clear("ai")
        self._attempts.pop((slug, pr.id, pr.source_commit), None)
        posted, delivered = self._post(provider, slug, pr, result, scope)
        approvable = result.should_approve and (scope.whole or bool(earlier.get("approvable")))
        if delivered:
            self.board.clear(review_key(slug, pr.id))
            self.metrics.record_review(slug, pr, result, posted)
            left_out = [path for path, _ in result.left_out]
            self._record(slug, pr, "success", posted, approvable=approvable, left_out=left_out)
            if repo.get("auto_approve") and approvable:
                provider.approve_pull_request(slug, pr.id)
        else:
            # Recorded as failed rather than tried again: the review is paid
            # for, and a token without write access would fail every time
            message = f"Could not post the review of PR #{pr.id} in {slug}. Check that the token may comment."
            self.board.report(review_key(slug, pr.id), message)
            self.metrics.record_review(slug, pr, result, 0, status="failed")
            self._record(slug, pr, "failed", error=message)
        return result

    # ------------------------------------------------------------------

    def _still_settling(self, slug: str, pr: PRInfo) -> bool:
        """Wait a little after a push, since several often come in a row."""
        minutes = self.config["polling"].get("settle_minutes") or 0
        if not minutes:
            return False
        now = self.clock()
        sha, since = self._first_seen.get((slug, pr.id), ("", now))
        if sha != pr.source_commit:
            self._first_seen[(slug, pr.id)] = (pr.source_commit, now)
            return True
        return now - since < minutes * 60

    def _fetch_tickets(self, pr: PRInfo) -> List[Ticket]:
        if not self.ticket_provider:
            return []
        tickets = [self.ticket_provider.get_ticket(key) for key in pr.ticket_keys[:5]]
        return [ticket for ticket in tickets if ticket]

    def _handle_failure(self, slug: str, pr: PRInfo, result: ReviewResult) -> None:
        if result.tokens_used:
            self.metrics.record_review(slug, pr, result, 0)
        if result.error_kind == "config":
            # The next one would fail the same way, and it isn't this PR's
            # fault: leave it unhandled so it's reviewed once this is fixed.
            self.board.report("ai", f"Reviews are not working. {result.error}")
            raise StopReviewing(result.error)

        key = (slug, pr.id, pr.source_commit)
        self._attempts[key] = self._attempts.get(key, 0) + 1
        if result.error_kind == "transient" and self._attempts[key] < MAX_ATTEMPTS:
            logger.warning(
                f"Review of PR #{pr.id} in {slug} failed ({self._attempts[key]}/{MAX_ATTEMPTS}), "
                f"trying again at the next poll: {result.error}"
            )
            return
        self._attempts.pop(key, None)
        self.board.report(review_key(slug, pr.id), f"The review of PR #{pr.id} in {slug} failed: {result.error}")
        self._record(slug, pr, "failed", error=result.error)

    def _post(self, provider, slug: str, pr: PRInfo, result: ReviewResult, scope) -> Tuple[int, bool]:
        """Returns the number of findings posted and whether the author got to see them."""
        by_path = {f.path: f for f in scope.files}
        posted = lost = 0
        for issue in result.issues:
            if not issue.line_number:
                continue
            diff = by_path[issue.file_path]
            # Hosts refuse lines they don't show in the diff. Then the finding
            # goes in a normal comment instead of getting lost.
            if provider.post_inline_comment(
                slug, pr.id, issue.file_path, issue.line_number, inline_comment(issue),
                commit_sha=pr.source_commit,
                old_path=diff.old_path, old_line=diff.line_map.get(issue.line_number),
            ) or provider.post_comment(slug, pr.id, detached_comment(issue)):
                posted += 1
            else:
                lost += 1
        summary = provider.post_comment(slug, pr.id, summary_comment(result, pr, scope.label))
        if summary:
            posted += sum(1 for issue in result.issues if not issue.line_number)
        return posted, summary and not lost

    def _record(
        self, slug: str, pr: PRInfo, status: str, comments: int = 0,
        error: Optional[str] = None, approvable: bool = False, left_out: Optional[List[str]] = None,
    ) -> None:
        self.state.record(
            slug, pr.id, pr.source_commit, status, comments, pr.ticket_keys, error, self.engine, approvable,
            left_out,
        )
