"""
Data models for FikaCheck
"""

from typing import List, Optional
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
    """Individual code issue found during review"""
    severity: str  # "critical", "warning", "info"
    category: str  # "security", "performance", "code-quality", "bug"
    title: str
    description: str
    file_path: str
    line_number: Optional[int] = None
    code_snippet: Optional[str] = None
    suggestion: Optional[str] = None


class ReviewResult(BaseModel):
    """Result of AI code review"""
    summary: str = ""
    issues: List[CodeIssue] = Field(default_factory=list)
    should_approve: bool
    has_ticket_context: bool = False
    ticket_keys: List[str] = Field(default_factory=list)
    tokens_used: int = 0  # Sum of input + output for metrics tracking
    input_tokens: int = 0  # Prompt / context tokens
    output_tokens: int = 0  # Completion tokens including reasoning
    reasoning_tokens: int = 0  # Subset of output_tokens used for hidden reasoning
    files_changed: int = 0  # Number of files in diff
    lines_changed: int = 0  # Lines added + removed

    @property
    def comment_count(self) -> int:
        return len(self.issues)
