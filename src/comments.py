"""The text FikaCheck posts on pull requests."""

import os
import re
from typing import List

from src.models import CodeIssue, PRInfo, ReviewResult

SEVERITY = {
    "critical": ("🔴", "Critical"),
    "warning": ("🟡", "Warning"),
    "info": ("🔵", "Info"),
}
CATEGORY = {
    "security": "Security",
    "performance": "Performance",
    "code-quality": "Code quality",
    "bug": "Bug",
}
LANGUAGE = {
    ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".jsx": "jsx", ".py": "python",
    ".java": "java", ".kt": "kotlin", ".go": "go", ".rs": "rust", ".cs": "csharp", ".rb": "ruby",
    ".php": "php", ".tf": "hcl", ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".sql": "sql",
    ".sh": "bash", ".html": "html", ".css": "css",
}
HEADER = "☕ **FikaCheck Review**"
MAX_LEFT_OUT_SHOWN = 20


def _prose(text: str) -> str:
    """
    Model output as plain text. "@Override" would notify the user called
    Override, so an invisible space goes after @ outside `code`.
    """
    parts = re.split(r"(`[^`\n]*`)", text.strip())
    return "".join(p if i % 2 else re.sub(r"@(?=\w)", "@\u200b", p) for i, p in enumerate(parts))


def _code_block(code: str, path: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    language = LANGUAGE.get(os.path.splitext(path)[1].lower(), "")
    return f"{fence}{language}\n{code.strip(chr(10))}\n{fence}"


def inline_comment(issue: CodeIssue) -> str:
    icon, _ = SEVERITY.get(issue.severity, ("⚪", ""))
    category = CATEGORY.get(issue.category, issue.category)
    parts = [f"{icon} **{category}: {_prose(issue.title)}**", _prose(issue.description)]
    if issue.suggestion and issue.suggestion.strip():
        parts.append(f"**Suggestion**\n{_code_block(issue.suggestion, issue.file_path)}")
    if issue.evidence.strip():
        parts.append(f"*Based on: {_prose(issue.evidence)}*")
    return "\n\n".join(parts)


def detached_comment(issue: CodeIssue) -> str:
    """For a finding the git host would not attach to its line."""
    parts = [f"📍 `{issue.file_path}:{issue.line_number}`"]
    if issue.code_snippet and issue.code_snippet.strip():
        parts.append(_code_block(issue.code_snippet, issue.file_path))
    return "\n\n".join([*parts, inline_comment(issue)])


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def summary_comment(result: ReviewResult, pr: PRInfo, scope: str = "") -> str:
    parts: List[str] = [HEADER]
    if not result.files_changed:
        parts.append("⚠️ **Not reviewed.** None of the changed files could be included.")
    elif not result.issues:
        parts.append("✅ **Looks good.** No issues found.")
    else:
        parts.append(f"⚠️ **{_plural(len(result.issues), 'issue')} found**")
        for severity, (icon, label) in SEVERITY.items():
            group = [i for i in result.issues if i.severity == severity]
            if not group:
                continue
            lines = [f"{icon} **{label}**"]
            for issue in group:
                lines.append(f"- {_prose(issue.title)} in `{issue.file_path}`")
                if issue.line_number is None:  # has no comment of its own
                    lines.append(f"  {' '.join(_prose(issue.description).split())}")
            parts.append("\n".join(lines))

    if result.left_out:
        lines = [f"👀 **Not reviewed: {_plural(len(result.left_out), 'file')}.** Please check by hand."]
        lines += [f"- `{path}`: {reason}" for path, reason in result.left_out[:MAX_LEFT_OUT_SHOWN]]
        if len(result.left_out) > MAX_LEFT_OUT_SHOWN:
            lines.append(f"- and {len(result.left_out) - MAX_LEFT_OUT_SHOWN} more")
        parts.append("\n".join(lines))

    footer = [
        "---",
        f"Reviewed {_plural(result.files_changed, 'file')}, {_plural(result.lines_changed, 'changed line')}"
        f"{f', {scope}' if scope else ''}. Commit `{pr.source_commit[:7]}`.",
    ]
    if pr.ticket_keys:
        footer.append(f"🔗 {', '.join(pr.ticket_keys)}")
    footer.append("🤖 Written by AI. Always verify with a human review.")
    parts.append("\n".join(footer[:2]) + "".join(f"\n\n{line}" for line in footer[2:]))
    return "\n\n".join(parts)
