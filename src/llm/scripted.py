"""
A backend that never contacts anyone. Used by dry runs, the offline demo and
the tests: it plays back prepared turns and remembers what it was sent.
"""

from typing import Callable, List, Optional, Union

from src.llm.base import Conversation, LLMBackend, LLMError, ToolResult, Turn

NO_FINDINGS = '{"issues": []}'
Step = Union[Turn, Exception, Callable[["ScriptedConversation"], Turn]]


class ScriptedBackend(LLMBackend):
    name = "scripted"

    def __init__(self, script: Optional[List[Step]] = None, model: str = "dry-run"):
        self.script = list(script or [])
        self.model = model
        self.conversations: List["ScriptedConversation"] = []

    def start(self, system, tools, schema=None) -> "ScriptedConversation":
        conversation = ScriptedConversation(self, system, tools, schema)
        self.conversations.append(conversation)
        return conversation


class ScriptedConversation(Conversation):
    def __init__(self, backend: ScriptedBackend, system: str, tools, schema):
        self.backend = backend
        self.system = system
        self.tools = tools
        self.schema = schema
        self.sent: List[str] = []
        self.results: List[ToolResult] = []
        self.tool_modes: List[str] = []

    def send(self, text: str) -> None:
        self.sent.append(text)

    def add_tool_results(self, results: List[ToolResult]) -> None:
        self.results.extend(results)

    def step(self, tools: str = "auto") -> Turn:
        self.tool_modes.append(tools)
        if not self.backend.script:
            return Turn(stop="done", text=NO_FINDINGS, model=self.backend.model)
        step = self.backend.script.pop(0)
        if isinstance(step, (LLMError, Exception)):
            raise step
        return step(self) if callable(step) else step
