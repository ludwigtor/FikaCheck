"""Turning the model's answer into findings worth posting."""

import json
from typing import Any, Dict, List, Tuple

from loguru import logger

from src.diffs import FileDiff
from src.models import CodeIssue

SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}


class UnreadableAnswer(Exception):
    pass


def parse_answer(text: str) -> List[Dict[str, Any]]:
    """The raw issue list from the final answer."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        data = json.loads(cleaned)
    except ValueError as e:
        raise UnreadableAnswer(f"the answer is not valid JSON ({e})") from e
    issues = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(issues, list):
        raise UnreadableAnswer("the answer has no list of issues")
    return issues


def select_findings(
    raw: List[Dict[str, Any]],
    files: List[FileDiff],
    min_confidence: float = 0.8,
    min_severity: str = "warning",
) -> Tuple[List[CodeIssue], List[str]]:
    """
    Keep the findings that are well-founded and point at the change.
    Returns (kept, dropped), where dropped says why for the log.
    """
    by_path = {f.path: f for f in files}
    kept: List[CodeIssue] = []
    dropped: List[str] = []
    seen = set()

    for item in raw:
        try:
            issue = CodeIssue(**item)
        except (TypeError, ValueError) as e:
            dropped.append(f"unreadable finding: {str(e).splitlines()[0]}")
            continue
        issue.severity = issue.severity.lower()
        reason = _objection(issue, by_path, min_confidence, min_severity)
        key = (issue.file_path, issue.line_number, issue.title.lower())
        if not reason and key in seen:
            reason = "reported twice"
        if reason:
            dropped.append(f"{issue.title} ({issue.file_path}:{issue.line_number}): {reason}")
            continue
        seen.add(key)
        kept.append(issue)

    for line in dropped:
        logger.info(f"Dropped finding: {line}")
    kept.sort(key=lambda i: -SEVERITY_RANK[i.severity])
    return kept, dropped


def _objection(issue: CodeIssue, by_path: Dict[str, FileDiff], min_confidence: float, min_severity: str) -> str:
    if issue.severity not in SEVERITY_RANK:
        return f"unknown severity {issue.severity}"
    if SEVERITY_RANK[issue.severity] < SEVERITY_RANK.get(min_severity, 1):
        return f"below the {min_severity} level"
    if issue.confidence < min_confidence:
        return f"confidence {issue.confidence:.2f} is below {min_confidence}"
    if not issue.evidence.strip():
        return "no evidence given"
    diff = by_path.get(issue.file_path)
    if diff is None:
        return "the file is not part of the reviewed change"
    if not issue.line_number or issue.line_number < 1:
        issue.line_number = None  # about the file as a whole, goes in the summary
    elif diff.line_map and issue.line_number not in diff.line_map:
        return "the line is not part of the reviewed change"
    elif not diff.line_map:
        issue.line_number = None  # a deleted file has no lines to attach to
    return ""
