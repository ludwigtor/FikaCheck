"""
FikaCheck — Main Polling Loop
Self-hosted AI code review bot for GitHub and Bitbucket, with optional
issue tracker (Jira) integration.

Polling-based by design: no webhooks, no inbound traffic, works behind
corporate firewalls.
"""

import fnmatch
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import yaml
from dotenv import load_dotenv
from loguru import logger

from indexer import RepoIndexer
from src.ai_reviewer import AIReviewer, _strip_diff_prefix
from src.metrics import MetricsTracker
from src.models import PRInfo, ReviewResult
from src.providers import create_providers, get_provider_for_repo
from src.runtime_state import is_paused
from src.state_manager import StateManager
from src.tickets import create_ticket_provider, extract_ticket_keys

# Load environment variables
load_dotenv()

# Load configuration
with open("config.yaml", "r") as f:
    config = yaml.safe_load(f)

# Setup logging
log_level = os.getenv("LOG_LEVEL", config["logging"]["level"])
log_file = config["logging"]["file"]
os.makedirs(os.path.dirname(log_file), exist_ok=True)

logger.remove()  # Remove default handler
logger.add(sys.stderr, level=log_level)
logger.add(
    log_file,
    format=config["logging"]["format"],
    level=log_level,
    rotation="10 MB"
)

# Initialize clients
git_providers = create_providers(config)
ticket_provider = create_ticket_provider(config)
ai_reviewer = AIReviewer(config)
state_manager = StateManager(config["state"]["file"])
metrics_tracker = MetricsTracker()


def matches_ignore_pattern(path: str, patterns: List[str]) -> bool:
    """
    Match a repo-relative path against the review.ignore_files patterns.

    - "dir/*"    matches the directory at the root or nested (web/dist/…)
    - "a/b.txt"  and other patterns with "/" glob-match the full path
    - "*.lock"   and other bare patterns glob-match the basename
    """
    basename = os.path.basename(path)
    for pattern in patterns:
        if pattern.endswith("/*"):
            dir_prefix = pattern[:-1]  # "dist/*" -> "dist/"
            if f"/{path}".find(f"/{dir_prefix}") != -1:
                return True
        elif "/" in pattern:
            if fnmatch.fnmatch(path, pattern):
                return True
        elif fnmatch.fnmatch(basename, pattern):
            return True
    return False


def filter_diff(diff: str, ignore_patterns: List[str]) -> str:
    """Filter out ignored files from diff"""
    lines = diff.split("\n")
    filtered_lines = []
    skip_file = False

    for line in lines:
        if line.startswith("diff --git"):
            parts = line.split()
            path = _strip_diff_prefix(parts[2]) if len(parts) >= 3 else ""
            skip_file = matches_ignore_pattern(path, ignore_patterns)

        if not skip_file:
            filtered_lines.append(line)

    return "\n".join(filtered_lines)


def format_inline_comment(issue: Any, pr_info: PRInfo) -> str:
    """Format inline comment from CodeIssue"""
    severity_emoji = {
        "critical": "🔴",
        "warning": "🟡",
        "info": "🔵"
    }

    category_label = {
        "security": "Security",
        "performance": "Performance",
        "code-quality": "Code Quality",
        "bug": "Bug"
    }

    ext_to_lang = {
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
        ".py": "python",
        ".tf": "hcl",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".json": "json",
        ".sql": "sql",
    }
    ext = os.path.splitext(issue.file_path)[1]
    lang = ext_to_lang.get(ext, "")

    emoji = severity_emoji.get(issue.severity, "⚪")
    category = category_label.get(issue.category, issue.category.title())

    comment = f"{emoji} **{category}: {issue.title}**\n\n"

    if issue.code_snippet:
        comment += f"**Current code:**\n```{lang}\n{issue.code_snippet}\n```\n\n"

    comment += f"**Issue:** {issue.description}\n\n"

    if issue.suggestion:
        comment += f"**Recommendation:**\n```{lang}\n{issue.suggestion}\n```\n\n"

    if pr_info.ticket_keys:
        comment += f"🔗 Related: {', '.join(pr_info.ticket_keys)}"

    return comment


def format_summary_comment(
    review_result: ReviewResult,
    pr_info: PRInfo,
    repo_config: Dict[str, Any]
) -> str:
    """Format summary comment to post on PR"""

    comment = "☕ **FikaCheck Review**\n\n"

    # Status line
    if review_result.comment_count == 0:
        comment += "✅ **Looks good** - 0 issues found\n"
    else:
        comment += f"⚠️ **{review_result.comment_count} issues found** - Please review\n\n"

        # Group by severity
        if review_result.issues:
            critical = [i for i in review_result.issues if i.severity == "critical"]
            warnings = [i for i in review_result.issues if i.severity == "warning"]
            info = [i for i in review_result.issues if i.severity == "info"]

            if critical:
                comment += f"🔴 **{len(critical)} Critical**\n"
                for issue in critical:
                    comment += f"- {issue.title} in `{issue.file_path}`\n"
                comment += "\n"

            if warnings:
                comment += f"🟡 **{len(warnings)} Warnings**\n"
                for issue in warnings:
                    comment += f"- {issue.title}\n"
                comment += "\n"

            if info:
                comment += f"🔵 **{len(info)} Info**\n"
                for issue in info:
                    comment += f"- {issue.title}\n"
                comment += "\n"

    # Ticket context
    if pr_info.ticket_keys:
        comment += f"🔗 Context: {', '.join(pr_info.ticket_keys)}\n"

    # Stats
    comment += "\n---\n"
    comment += f"**Reviewed:** {review_result.files_changed} files, {review_result.lines_changed} lines changed\n"
    comment += f"📊 Commit: `{pr_info.source_commit[:7]}`\n\n"
    comment += "🤖 Always verify with human review"

    return comment


def process_pull_request(
    git_provider,
    repo_slug: str,
    pr_info: PRInfo,
    repo_config: Dict[str, Any]
):
    """Process a single pull request"""
    try:
        # Check if already reviewed at this commit SHA
        if state_manager.is_reviewed(repo_slug, pr_info.id, pr_info.source_commit):
            logger.debug(f"PR #{pr_info.id} already reviewed at SHA {pr_info.source_commit[:7]}, skipping")
            return

        logger.info(f"Processing PR #{pr_info.id} in {repo_slug}: {pr_info.title}")

        # Fetch PR diff
        diff = git_provider.get_pull_request_diff(repo_slug, pr_info.id)
        if not diff:
            logger.warning(f"No diff found for PR #{pr_info.id}")
            return

        # Filter diff
        filtered_diff = filter_diff(diff, config["review"]["ignore_files"])

        # Merge provider-native ticket keys with keys found in title/branch/description
        pr_info.ticket_keys = sorted(set(pr_info.ticket_keys) | set(extract_ticket_keys(pr_info)))

        # Fetch tickets if an issue tracker is configured
        tickets = []
        if ticket_provider and pr_info.ticket_keys:
            logger.info(f"Fetching {len(pr_info.ticket_keys)} tickets: {pr_info.ticket_keys}")
            for key in pr_info.ticket_keys:
                ticket = ticket_provider.get_ticket(key)
                if ticket:
                    tickets.append(ticket)
        elif not ticket_provider:
            logger.debug("No ticket provider configured — skipping ticket context")
        else:
            logger.info(f"No tickets linked to PR #{pr_info.id}")

        # Perform AI review
        logger.info(f"Starting AI review for PR #{pr_info.id}")
        review_result = ai_reviewer.review_code(
            pr_info=pr_info,
            diff=filtered_diff,
            repo_config=repo_config,
            tickets=tickets,
            git_provider=git_provider,
        )

        # Determine review status from summary. A failed or skipped review
        # must never render the normal "Looks good - 0 issues" summary.
        summary_text = review_result.summary or ""
        if summary_text.startswith("❌"):
            review_status = "failed"
            error_msg = summary_text
        elif summary_text.startswith("⚠️"):
            review_status = "skipped"
            error_msg = summary_text
        else:
            review_status = "success"
            error_msg = None

        comments_posted = 0
        if review_status == "success":
            # Post inline comments. GitHub rejects inline comments on lines
            # that aren't part of the diff hunks (HTTP 422) — e.g. deleted
            # lines or context outside the hunk — so on failure the finding
            # is posted as a regular PR comment instead of being lost.
            for issue in review_result.issues:
                if issue.line_number:
                    try:
                        formatted_comment = format_inline_comment(issue, pr_info)
                        success = git_provider.post_inline_comment(
                            repo_slug, pr_info.id,
                            issue.file_path, issue.line_number, formatted_comment,
                            commit_sha=pr_info.source_commit,
                        )
                        if not success:
                            logger.info(
                                f"Inline comment rejected for {issue.file_path}:{issue.line_number} "
                                "— posting as PR comment instead"
                            )
                            fallback = (
                                f"📍 `{issue.file_path}:{issue.line_number}` "
                                f"*(could not attach inline — line is outside the visible diff)*\n\n"
                                f"{formatted_comment}"
                            )
                            success = git_provider.post_comment(repo_slug, pr_info.id, fallback)
                        if success:
                            comments_posted += 1
                    except Exception as e:
                        logger.error(f"Failed to post inline comment for {issue.file_path}:{issue.line_number}: {e}")

            summary = format_summary_comment(review_result, pr_info, repo_config)
            git_provider.post_comment(repo_slug, pr_info.id, summary)
            logger.info(f"Posted review summary to PR #{pr_info.id}")

            # Auto-approve if configured and appropriate
            if repo_config.get("auto_approve") and review_result.should_approve:
                logger.info(f"Auto-approving PR #{pr_info.id}")
                git_provider.approve_pull_request(repo_slug, pr_info.id)

        elif review_status == "skipped":
            # Actionable for the author (e.g. "PR too large — please split")
            git_provider.post_comment(
                repo_slug, pr_info.id, f"☕ **FikaCheck Review**\n\n{summary_text}"
            )
            logger.warning(f"PR #{pr_info.id} in {repo_slug} skipped: {summary_text}")

        else:  # failed — log only, don't leave a misleading comment
            logger.error(f"Review of PR #{pr_info.id} in {repo_slug} failed: {summary_text}")

        # Mark as reviewed with commit SHA
        state_manager.mark_reviewed(
            repo_slug,
            pr_info.id,
            pr_info.source_commit,
            ticket_keys=pr_info.ticket_keys,
            comment_count=comments_posted,
            status=review_status,
            error_message=error_msg,
        )

        # Track metrics for the dashboard — successful reviews only, so
        # failures don't inflate "PRs reviewed" and the hours-saved estimate
        if review_status == "success":
            metrics_tracker.record_review(
                repo_slug=repo_slug,
                pr_id=pr_info.id,
                comment_count=comments_posted,
                tokens_used=review_result.tokens_used,
                input_tokens=review_result.input_tokens,
                output_tokens=review_result.output_tokens,
                reasoning_tokens=review_result.reasoning_tokens,
            )

            if comments_posted > 0:
                issue_word = "issue" if comments_posted == 1 else "issues"
                logger.warning(
                    f"🔴 PR #{pr_info.id} in {repo_slug}: posted {comments_posted} {issue_word} — "
                    f"{pr_info.title}"
                )
            else:
                logger.info(f"✓ PR #{pr_info.id} reviewed clean (no issues)")

    except Exception as e:
        import traceback
        logger.error(f"Error processing PR #{pr_info.id}: {e}")
        logger.error(f"Full traceback:\n{traceback.format_exc()}")


# Tracks repos for which an auto-index is currently running, so we don't
# trigger duplicate indexing for the same repo across rapid polling cycles.
_auto_indexing_in_progress = set()
# Failed indexing attempts back off instead of retrying every poll cycle —
# retry loops against a broken store are how storage quotas fill up.
_auto_index_retry_after: Dict[str, float] = {}
AUTO_INDEX_RETRY_SECONDS = 6 * 3600


def _ensure_new_repos_indexed(enabled_repos):
    """
    Trigger background indexing for any enabled repo not yet in the
    vector store registry. Every model uses the index through the
    search_codebase function tool.
    """
    vs_path = Path("data/vector_stores.json")
    if vs_path.exists():
        try:
            with open(vs_path) as f:
                registry = json.load(f)
        except Exception as e:
            logger.error(f"Failed to read vector_stores.json: {e}")
            return
    else:
        registry = {}

    now = time.time()
    missing = [
        r for r in enabled_repos
        if r["slug"] not in registry
        and r["slug"] not in _auto_indexing_in_progress
        and now >= _auto_index_retry_after.get(r["slug"], 0)
    ]

    if not missing:
        return

    # Mark them busy synchronously so the next poll cycle doesn't re-trigger
    for r in missing:
        _auto_indexing_in_progress.add(r["slug"])

    def do_index_new():
        try:
            indexer = RepoIndexer(config)
            for repo in missing:
                slug = repo["slug"]
                branch = repo.get("index_branch", "main")
                try:
                    provider = get_provider_for_repo(git_providers, config, repo)
                    logger.info(f"Auto-indexing newly added repo: {slug} @ {branch}")
                    vs_id = indexer.index_repo(slug, branch=branch, provider=provider)
                    if not vs_id:
                        raise RuntimeError("indexing returned no vector store id")
                except Exception as e:
                    _auto_index_retry_after[slug] = time.time() + AUTO_INDEX_RETRY_SECONDS
                    logger.error(
                        f"Failed to auto-index {slug}: {e} — "
                        f"next attempt in {AUTO_INDEX_RETRY_SECONDS // 3600}h"
                    )
                finally:
                    _auto_indexing_in_progress.discard(slug)
        except Exception as e:
            logger.error(f"Auto-indexer thread failed: {e}")
            for r in missing:
                _auto_indexing_in_progress.discard(r["slug"])

    threading.Thread(target=do_index_new, daemon=True, name="auto-indexer").start()


def poll_repositories():
    """Poll all enabled repositories for new/updated PRs"""
    logger.info("Polling repositories for PRs...")

    # RELOAD CONFIG - Allow live updates from the Control Panel without restart
    global config
    try:
        with open("config.yaml", "r") as f:
            config = yaml.safe_load(f)
        # Propagate to the reviewer so control-panel edits to the default
        # prompt / review settings apply without a restart
        ai_reviewer.config = config
        ai_reviewer.ai_config = config["ai"]
        new_model = config["ai"]["model"]
        if new_model != ai_reviewer.model:
            logger.info(f"Review model changed: {ai_reviewer.model} → {new_model}")
            ai_reviewer.model = new_model
        logger.debug("Reloaded config.yaml")
    except Exception as e:
        logger.error(f"Failed to reload config, using cached version: {e}")

    enabled_repos = [r for r in config["repositories"] if r.get("enabled")]

    if not enabled_repos:
        logger.warning("No enabled repositories configured!")
        return

    # Auto-index any newly enabled repo that doesn't have a vector store yet
    _ensure_new_repos_indexed(enabled_repos)

    for repo_config in enabled_repos:
        repo_slug = repo_config["slug"]

        try:
            git_provider = get_provider_for_repo(git_providers, config, repo_config)

            prs = git_provider.get_open_pull_requests(repo_slug)
            if prs is None:
                continue  # API error (already logged) — skip bootstrap/cleanup this cycle

            # First time we see this repo (fresh install or repo added via
            # the control panel): mark its existing PRs as seen instead of
            # flooding them all with reviews. Note this runs before the
            # draft filter — pre-existing drafts count as seen too.
            if not state_manager.has_repo(repo_slug):
                state_manager.bootstrap_repo_from_prs(repo_slug, prs)
                continue

            # Cleanup closed/merged PRs from state. Uses the UNFILTERED
            # list: drafts are still open and must keep their reviewed
            # state, or un-drafting would re-review the same commit.
            state_manager.cleanup_old_prs(repo_slug, [pr.id for pr in prs])

            # Filter drafts if configured
            if config["polling"].get("skip_drafts", True):
                prs = [pr for pr in prs if pr.state != "DRAFT"]

            if not prs:
                logger.debug(f"No PRs to review in {repo_slug}")
                continue

            logger.info(f"Found {len(prs)} PRs in {repo_slug}")

            # Process each PR
            for pr in prs:
                process_pull_request(git_provider, repo_slug, pr, repo_config)

        except Exception as e:
            logger.error(f"Error polling repository {repo_slug}: {e}", exc_info=True)


def run_weekly_indexing():
    """
    Index all enabled repos into OpenAI Vector Store.
    Runs every Monday at 02:00. New repos are indexed on-demand via
    _ensure_new_repos_indexed() called from the polling loop.
    """
    from datetime import timedelta

    def do_index():
        logger.info("=" * 60)
        logger.info("Weekly vector store indexing starting...")
        logger.info("=" * 60)
        try:
            indexer = RepoIndexer(config)
            repos = [r for r in config["repositories"] if r.get("enabled")]
            for repo in repos:
                slug = repo["slug"]
                branch = repo.get("index_branch", "main")
                try:
                    provider = get_provider_for_repo(git_providers, config, repo)
                    vs_id = indexer.index_repo(slug, branch=branch, provider=provider)
                    if vs_id:
                        logger.info(f"✅ Indexed {slug} → {vs_id}")
                    else:
                        logger.warning(f"❌ Failed to index {slug}")
                except Exception as e:
                    logger.error(f"Error indexing {slug}: {e}")
        except Exception as e:
            logger.error(f"Weekly indexing failed: {e}")
        logger.info("Weekly indexing complete")

    def scheduler():
        while True:
            now = datetime.now()
            # Next Monday 02:00 — including today, if it's Monday before 02:00
            days_ahead = (7 - now.weekday()) % 7
            next_run = (now + timedelta(days=days_ahead)).replace(
                hour=2, minute=0, second=0, microsecond=0
            )
            if next_run <= now:
                next_run += timedelta(days=7)
            sleep_seconds = (next_run - now).total_seconds()
            logger.info(f"Next indexing scheduled for {next_run.strftime('%Y-%m-%d %H:%M')}")
            time.sleep(sleep_seconds)
            do_index()

    thread = threading.Thread(target=scheduler, daemon=True, name="indexer")
    thread.start()
    logger.info("Weekly indexer scheduler started (Monday 02:00). New repos auto-indexed on first poll.")


def main():
    """Main polling loop"""
    logger.info("=" * 60)
    logger.info("FikaCheck — Starting")
    logger.info("=" * 60)
    logger.info("Mode: Polling (no webhooks)")
    logger.info(f"Interval: {config['polling']['interval_seconds']} seconds")
    logger.info(f"Enabled repositories: {[r['slug'] for r in config['repositories'] if r.get('enabled')]}")

    # Test connections
    logger.info("Testing connections...")
    for name, provider in git_providers.items():
        if not provider.test_connection():
            logger.error(f"{name} connection failed! Check credentials.")
            sys.exit(1)

    if ticket_provider and not ticket_provider.test_connection():
        logger.warning(
            f"Ticket provider ({ticket_provider.name}) connection failed — "
            "reviews will run without ticket context until fixed."
        )

    logger.info("All connections OK! Starting polling loop...")

    # Start weekly vector store indexer in background
    run_weekly_indexing()
    logger.info("")

    # New repos (including everything on a fresh install) are bootstrapped
    # in the polling loop the first time they are seen — existing open PRs
    # are marked as seen without being reviewed.

    # Show stats
    stats = state_manager.get_stats()
    logger.info(f"Stats: {stats['total_prs_reviewed']} PRs reviewed, {stats['total_comments_posted']} comments posted")
    logger.info("")

    # Main polling loop
    last_export = datetime.now().date()

    logger.info("Reviewer starting in PAUSED mode - use the Control Panel to start.")

    try:
        while True:
            if is_paused():
                time.sleep(5)  # Check every 5s if unpaused
                continue

            poll_repositories()

            # Export daily summary at midnight
            today = datetime.now().date()
            if today != last_export:
                logger.info("Exporting daily metrics summary...")
                metrics_tracker.export_daily_summary()
                last_export = today

            # Re-read each cycle so control-panel/config changes apply live
            interval = config["polling"].get("interval_seconds", 300)
            logger.info(f"Sleeping for {interval} seconds...")
            time.sleep(interval)

    except KeyboardInterrupt:
        logger.info("\nShutting down gracefully...")

        # Export final metrics
        metrics_tracker.export_daily_summary()

        # Show final stats
        stats = state_manager.get_stats()
        logger.info(f"Final stats: {stats}")

        # Print executive summary
        try:
            metrics_tracker.print_executive_summary()
        except Exception:
            pass  # Don't crash on metrics display

        logger.info("Goodbye!")
        sys.exit(0)


if __name__ == "__main__":
    main()
