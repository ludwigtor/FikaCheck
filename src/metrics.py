"""
Review and indexing history, one JSON object per line under metrics/.

The control panel builds its numbers from these files.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from loguru import logger

from src.times import now_text, parse_time

# Reading speed for careful review, in changed lines per hour. The usual
# recommendation is 200 to 500 lines per hour.
REVIEW_LINES_PER_HOUR = 400
MIN_MINUTES, MAX_MINUTES = 2, 60
# For entries from earlier versions, which did not record the size
DEFAULT_MINUTES = 12


def read_jsonl(path) -> List[dict]:
    """Read a JSONL file, skipping damaged lines instead of losing the day."""
    path = Path(path)
    entries = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                if isinstance(entry, dict):
                    entries.append(entry)
                else:
                    logger.warning(f"Skipping damaged line in {path}")
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.error(f"Failed to read {path}: {e}")
    return entries


def minutes_saved(entry: dict) -> float:
    lines = entry.get("lines_changed")
    if not lines:
        return DEFAULT_MINUTES
    return min(MAX_MINUTES, max(MIN_MINUTES, lines * 60 / REVIEW_LINES_PER_HOUR))


def is_completed(entry: dict) -> bool:
    return entry.get("status", "success") == "success"


class Metrics:
    def __init__(self, folder="metrics", read_only: bool = False):
        self.read_only = read_only
        self.folder = Path(folder)

    # -- writing -----------------------------------------------------------

    def _append(self, kind: str, entry: Dict[str, Any]) -> None:
        if self.read_only:
            return
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(self.folder / f"{kind}_{datetime.now():%Y-%m-%d}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"timestamp": now_text(), **entry}, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.error(f"Failed to write metrics: {e}")

    def record_review(self, slug: str, pr, result, comments: int, status: Optional[str] = None) -> None:
        """Log a review. Failed ones too, since they also use tokens."""
        findings: Dict[str, int] = {}
        for issue in result.issues:
            for key in (f"severity:{issue.severity}", f"category:{issue.category}"):
                findings[key] = findings.get(key, 0) + 1
        self._append("reviews", {
            "repo": slug,
            "pr_id": pr.id,
            "title": pr.title,
            "commit": pr.source_commit,
            "status": status or result.status,
            "comments": comments,
            "findings": findings,
            "files_changed": result.files_changed,
            "lines_changed": result.lines_changed,
            "model": result.model,
            "lookups": result.lookups,
            "tokens": result.tokens_used,
            "input_tokens": result.input_tokens,
            "cached_tokens": result.cached_tokens,
            "output_tokens": result.output_tokens,
            "reasoning_tokens": result.reasoning_tokens,
        })

    def record_indexing(self, slug: str, branch: str, files: int, characters: int) -> None:
        self._append("indexing", {
            "repo": slug,
            "branch": branch,
            "files": files,
            "chars": characters,
            "estimated_tokens": characters // 4,
        })

    # -- reading -----------------------------------------------------------

    def _entries(self, kind: str, days: Optional[int]) -> Iterator[dict]:
        if days is None:
            for path in sorted(self.folder.glob(f"{kind}_*.jsonl")):
                yield from read_jsonl(path)
            return
        today = datetime.now()
        for back in range(days - 1, -1, -1):
            yield from read_jsonl(self.folder / f"{kind}_{today - timedelta(days=back):%Y-%m-%d}.jsonl")

    def reviews(self, days: Optional[int] = None) -> List[dict]:
        """Every logged review, oldest first. days=1 is today, None is everything."""
        return list(self._entries("reviews", days))

    def indexing(self, days: Optional[int] = None) -> List[dict]:
        return list(self._entries("indexing", days))

    def reviews_in_last_hour(self) -> int:
        since = datetime.now().astimezone() - timedelta(hours=1)
        times = [parse_time(entry.get("timestamp")) for entry in self.reviews(days=2)]
        return sum(1 for time in times if time and time >= since)


def summarize(reviews: List[dict]) -> Dict[str, Any]:
    """The numbers shown in the control panel for a set of log entries."""
    done = [entry for entry in reviews if is_completed(entry)]
    severity: Dict[str, int] = {}
    category: Dict[str, int] = {}
    for entry in done:
        for key, count in (entry.get("findings") or {}).items():
            kind, _, name = key.partition(":")
            target = severity if kind == "severity" else category
            target[name] = target.get(name, 0) + count
    return {
        "prs_reviewed": len({(e.get("repo"), e.get("pr_id")) for e in done}),
        "reviews": len(done),
        "failed": len(reviews) - len(done),
        "issues_found": sum(entry.get("comments") or 0 for entry in done),
        "hours_saved_estimate": round(sum(map(minutes_saved, done)) / 60, 1),
        "by_severity": severity,
        "by_category": category,
    }
