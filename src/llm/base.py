"""
The interface the review engine talks to.

A backend opens a Conversation. The conversation keeps the vendor's own
message history and only ever appends to it: both vendors bill repeated
history at a fraction of the price as long as the beginning is unchanged,
and Claude rejects requests where earlier turns were edited.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Usage:
    """
    Token counts for one or more requests.

    `input` is everything sent, with `cached` and `cache_write` as parts of
    it. The vendors disagree on this, so each backend converts to this form.
    """
    input: int = 0
    cached: int = 0
    cache_write: int = 0
    output: int = 0
    reasoning: int = 0
    cost_usd: float = 0.0

    @property
    def total(self) -> int:
        return self.input + self.output

    def add(self, other: "Usage") -> None:
        for name in ("input", "cached", "cache_write", "output", "reasoning", "cost_usd"):
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any]
    #: Set when the model's arguments could not be read. The tool is not run.
    invalid: Optional[str] = None


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Turn:
    """
    One model response.

    stop is "tools" (run the calls), "done", "length" (cut off by the output
    limit), "refused", or "bad_schema" (discard and ask again).
    """
    stop: str
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""


class LLMError(Exception):
    """
    A request that failed, sorted by what to do about it.

    kind:
      "config"     the key, model or credit is wrong: every review would fail,
                   so stop and tell the operator. Nothing is marked as reviewed.
      "transient"  worth another try later.
      "permanent"  this review can't succeed as it stands.
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class Conversation(ABC):
    @abstractmethod
    def send(self, text: str) -> None:
        """Queue a user message."""

    @abstractmethod
    def add_tool_results(self, results: List[ToolResult]) -> None:
        """Answer every tool call of the last turn."""

    @abstractmethod
    def step(self, tools: str = "auto") -> Turn:
        """
        Ask the model for its next turn.

        tools: "auto", "required" (must look something up, where the model
        supports being told so) or "none" (must answer now).
        """


class LLMBackend(ABC):
    name: str = "base"
    model: str = ""

    @abstractmethod
    def start(
        self,
        system: str,
        tools: List[Dict[str, Any]],
        schema: Optional[Dict[str, Any]] = None,
    ) -> Conversation:
        """
        Open a conversation.

        tools:  dicts with name, description and parameters (JSON schema).
        schema: JSON schema the final answer must match.
        """

    def complete(self, system: str, prompt: str) -> Turn:
        """One question, one answer, no tools."""
        conversation = self.start(system, [])
        conversation.send(prompt)
        return conversation.step()
