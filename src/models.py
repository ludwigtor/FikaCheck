"""
Data models for FikaCheck
"""

from typing import List, Optional, Tuple

from pydantic import BaseModel, Field


class Ticket(BaseModel):
    """Issue tracker ticket information (Jira, etc.)"""
    key: str  # e.g., "PROJ-123"
    summary: str
    description: Optional[str] = None
    issue_type: Optional[str] = None  # Bug, Feature, Task, etc
    status: Optional[str] = None
    priority: Optional[str] = None
    assignee: Optional[str] = None

    def to_context_string(self) -> str:
        """Format as context for AI"""
        parts = [
            f"TICKET: {self.key}",
            f"Title: {self.summary}",
        ]

        if self.issue_type:
            parts.append(f"Type: {self.issue_type}")

        if self.description:
            parts.append(f"\nDescription:\n{self.description}")

        if self.status:
            parts.append(f"\nStatus: {self.status}")

        if self.priority:
            parts.append(f"Priority: {self.priority}")

        if self.assignee:
            parts.append(f"Assignee: {self.assignee}")

        return "\n".join(parts)


class PRInfo(BaseModel):
    """Pull request information, normalised across git providers"""
    id: int
    title: str
    description: Optional[str] = None
    author: str
    source_branch: str
    source_commit: str  # HEAD commit SHA
    destination_branch: str
    state: str  # OPEN, DRAFT, MERGED, DECLINED
    created_on: str
    updated_on: str
    version: int = 0  # Bitbucket PR version (0 on providers without one)
    ticket_keys: List[str] = Field(default_factory=list)  # Linked ticket keys


class CodeIssue(BaseModel):
    """One problem found during review"""
    severity: str  # "critical", "warning", "info"
    category: str  # "security", "performance", "code-quality", "bug"
    title: str
    description: str
    file_path: str
    line_number: Optional[int] = None
    code_snippet: Optional[str] = None
    suggestion: Optional[str] = None
    evidence: str = ""
    confidence: float = 0.0


class ReviewResult(BaseModel):
    """
    Result of one AI review.

    status is "success" or "failed". For a failure, `error` says why and
    `error_kind` what to do about it (see src.llm.base.LLMError).
    """
    status: str = "success"
    error: Optional[str] = None
    error_kind: Optional[str] = None

    issues: List[CodeIssue] = Field(default_factory=list)
    #: Findings the model returned that did not meet the bar, with the reason
    dropped: List[str] = Field(default_factory=list)
    #: (path, reason) for changed files the model never saw
    left_out: List[Tuple[str, str]] = Field(default_factory=list)
    files_changed: int = 0
    lines_changed: int = 0

    model: str = ""
    lookups: int = 0  # tool calls the model made
    input_tokens: int = 0  # everything sent, cached parts included
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0  # including reasoning
    reasoning_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def tokens_used(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def should_approve(self) -> bool:
        """Good enough to approve, as far as this review saw."""
        return (
            self.status == "success"
            and not self.left_out
            and len(self.issues) < 5
            and all(issue.severity != "critical" for issue in self.issues)
        )
