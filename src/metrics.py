"""
Metrics Tracking for FikaCheck

Tracks review activity, costs, and findings for the dashboard.
Exports to JSONL files under metrics/.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import List

from loguru import logger

# Pricing in USD per 1M tokens. Defaults match gpt-5.1-codex-mini.
# Update if you change the model in config.yaml.
PRICE_INPUT_PER_1M_USD = 0.25
PRICE_OUTPUT_PER_1M_USD = 2.00
# Embedding model used by OpenAI Vector Stores (text-embedding-3-small).
PRICE_EMBEDDING_PER_1M_USD = 0.02
# Fallback split when an old log entry lacks input/output breakout.
INPUT_TOKEN_RATIO = 0.7
# Average human review time saved per PR, used for the dashboard estimate.
MINUTES_SAVED_PER_PR = 12


def read_jsonl(path) -> List[dict]:
    """
    Read a JSONL file, skipping corrupt lines instead of discarding the
    whole file — one torn write must not wipe a day's metrics.
    """
    path = Path(path)
    if not path.exists():
        return []
    entries = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning(f"Skipping corrupt line in {path}")
    except Exception as e:
        logger.error(f"Failed to read {path}: {e}")
    return entries


def review_cost_usd(review: dict) -> float:
    """Compute USD cost for one review log entry, with backward-compat fallback."""
    in_t = review.get("input_tokens", 0) or 0
    out_t = review.get("output_tokens", 0) or 0
    if in_t == 0 and out_t == 0:
        total = review.get("tokens", 0) or 0
        in_t = int(total * INPUT_TOKEN_RATIO)
        out_t = total - in_t
    return (in_t * PRICE_INPUT_PER_1M_USD + out_t * PRICE_OUTPUT_PER_1M_USD) / 1_000_000


class MetricsTracker:
    """Track and export review activity metrics"""

    def __init__(self, metrics_dir: str = "metrics"):
        self.metrics_dir = Path(metrics_dir)
        self.metrics_dir.mkdir(exist_ok=True)

        self.session_start = datetime.now()
        self.reviews_this_session = 0
        self.comments_this_session = 0
        self.tokens_this_session = 0

    def record_review(
        self,
        repo_slug: str,
        pr_id: int,
        comment_count: int,
        tokens_used: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
    ):
        """Record a completed review"""
        self.reviews_this_session += 1
        self.comments_this_session += comment_count
        self.tokens_this_session += tokens_used

        self._append_to_daily_log({
            "timestamp": datetime.now().isoformat(),
            "repo": repo_slug,
            "pr_id": pr_id,
            "comments": comment_count,
            "tokens": tokens_used,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
        })

    def _append_to_daily_log(self, entry: dict):
        """Append review entry to today's log file"""
        today = datetime.now().strftime("%Y-%m-%d")
        log_file = self.metrics_dir / f"reviews_{today}.jsonl"

        try:
            with open(log_file, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            logger.error(f"Failed to write metrics: {e}")

    def _indexing_cost_usd(self, date: str) -> float:
        """Embedding cost from indexing events on a given date."""
        idx_file = self.metrics_dir / f"indexing_{date}.jsonl"
        cost = 0.0
        for ev in read_jsonl(idx_file):
            tokens = ev.get("estimated_tokens") or 0
            cost += (tokens * PRICE_EMBEDDING_PER_1M_USD) / 1_000_000
        return cost

    def export_daily_summary(self) -> dict:
        """Export summary for today. Returns dict used for dashboard/reporting."""
        today = datetime.now().strftime("%Y-%m-%d")
        reviews = self._read_daily_reviews(today)

        total_reviews = len(reviews)
        total_comments = sum(r.get("comments", 0) for r in reviews)
        total_tokens = sum(r.get("tokens", 0) for r in reviews)

        cost_usd = sum(review_cost_usd(r) for r in reviews)
        cost_usd += self._indexing_cost_usd(today)

        hours_saved = (total_reviews * MINUTES_SAVED_PER_PR) / 60

        summary = {
            "date": today,
            "prs_reviewed": total_reviews,
            "issues_found": total_comments,
            "cost_usd": round(cost_usd, 2),
            "hours_saved_estimate": round(hours_saved, 1),
            "total_tokens": total_tokens,
        }

        summary_file = self.metrics_dir / f"summary_{today}.json"
        with open(summary_file, "w") as f:
            json.dump(summary, f, indent=2)

        logger.info(
            f"Daily summary: {total_reviews} PRs, ${cost_usd:.2f} cost, {hours_saved:.1f}h saved"
        )

        return summary

    def _read_daily_reviews(self, date: str) -> List[dict]:
        """Read all reviews for a given date"""
        return read_jsonl(self.metrics_dir / f"reviews_{date}.jsonl")

    def get_30day_summary(self) -> dict:
        """
        Get summary for last 30 days.

        Reads the raw reviews_*.jsonl event logs directly so today's reviews
        show up immediately.
        """
        total_reviews = 0
        total_comments = 0
        cost_usd = 0.0

        for i in range(30):
            date = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
            for review in self._read_daily_reviews(date):
                total_reviews += 1
                total_comments += review.get("comments", 0)
                cost_usd += review_cost_usd(review)
            cost_usd += self._indexing_cost_usd(date)

        hours_saved = (total_reviews * MINUTES_SAVED_PER_PR) / 60

        return {
            "period": "last_30_days",
            "prs_reviewed": total_reviews,
            "issues_found": total_comments,
            "total_cost_usd": round(cost_usd, 2),
            "hours_saved_estimate": round(hours_saved, 1),
        }

    def print_executive_summary(self):
        """Print executive summary to console"""
        summary = self.get_30day_summary()

        print("\n" + "─" * 61)
        print("  FIKACHECK — AI CODE REVIEWER")
        print("  Last 30 Days")
        print("─" * 61)
        print()
        print(f"  📊 {summary['prs_reviewed']} PRs Reviewed    💰 ${summary['total_cost_usd']} Cost")
        print(f"  🐛 {summary['issues_found']} Issues Found     ⏱️  {summary['hours_saved_estimate']} Hours Saved*")
        print()
        print(f"  *Estimated: {MINUTES_SAVED_PER_PR}min avg review time per PR")
        print("─" * 61 + "\n")
