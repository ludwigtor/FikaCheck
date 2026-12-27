"""Anthropic backend (Claude, Messages API)."""

from typing import Any, Dict, List, Optional

import anthropic

from src.config import AISettings, env
from src.llm.base import Conversation, LLMBackend, LLMError, ToolCall, ToolResult, Turn, Usage
from src.pricing import cost_usd

FALLBACK_BETA = "server-side-fallback-2026-07-01"

_STOPS = {
    "end_turn": "done",
    "stop_sequence": "done",
    "tool_use": "tools",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "refused",
    "schema_enforcement_failed": "bad_schema",
}


def translate_error(e: Exception) -> LLMError:
    if isinstance(e, LLMError):
        return e
    status = getattr(e, "status_code", None)
    # A monthly spend cap arrives as a 429 that no amount of waiting fixes
    if status == 402 or "SpendLimit" in type(e).__name__:
        return LLMError("config", f"The Anthropic account is out of credit or over its limit: {e}")
    if status in (401, 403):
        return LLMError("config", f"Anthropic rejected the API key: {e}")
    if status == 404:
        return LLMError("config", f"Anthropic does not offer this model to your account: {e}")
    if isinstance(e, anthropic.APIConnectionError) or status in (408, 409, 429) or (status or 0) >= 500:
        return LLMError("transient", f"Anthropic is unavailable or rate limited: {e}")
    return LLMError("permanent", f"Anthropic rejected the request: {e}")


def supports_refusal_fallback(model: str) -> bool:
    return model.startswith(("claude-opus-5", "claude-sonnet-5", "claude-fable-5"))


class AnthropicBackend(LLMBackend):
    name = "anthropic"

    def __init__(self, settings: AISettings, client: Optional[anthropic.Anthropic] = None):
        self.settings = settings
        self.model = settings.model
        self.client = client or anthropic.Anthropic(api_key=env("ANTHROPIC_API_KEY"), max_retries=3)

    def start(self, system, tools, schema=None) -> "AnthropicConversation":
        return AnthropicConversation(self, system, tools, schema)


class AnthropicConversation(Conversation):
    def __init__(self, backend: AnthropicBackend, system: str, tools: List[Dict], schema: Optional[Dict]):
        self.backend = backend
        self.messages: List[Dict[str, Any]] = []
        settings = backend.settings

        output_config: Dict[str, Any] = {"effort": settings.effort}
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        self.options: Dict[str, Any] = {
            "system": system,
            "output_config": output_config,
            # Caches the conversation so far, so each step only pays full
            # price for what the previous one added
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            self.options["tools"] = [
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "input_schema": tool["parameters"],
                    "strict": True,
                }
                for tool in tools
            ]
        if settings.refusal_fallback and supports_refusal_fallback(backend.model):
            self.options["betas"] = [FALLBACK_BETA]
            self.options["fallbacks"] = "default"

    def send(self, text: str) -> None:
        self._append_user([{"type": "text", "text": text}])

    def add_tool_results(self, results: List[ToolResult]) -> None:
        self._append_user([
            {
                "type": "tool_result",
                "tool_use_id": result.call_id,
                "content": result.content,
                **({"is_error": True} if result.is_error else {}),
            }
            for result in results
        ])

    def _append_user(self, blocks: List[Dict]) -> None:
        # Roles alternate: text queued right after tool results joins them
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages[-1]["content"].extend(blocks)
        else:
            self.messages.append({"role": "user", "content": blocks})

    def step(self, tools: str = "auto") -> Turn:
        options = dict(self.options)
        if "tools" in options:
            # Current Claude models refuse to be forced into a tool call, so
            # "required" is left to the prompt and the engine's follow-up.
            options["tool_choice"] = {"type": "none" if tools == "none" else "auto"}
        try:
            with self.backend.client.beta.messages.stream(
                model=self.backend.model,
                max_tokens=self.backend.settings.max_output_tokens,
                messages=self.messages,
                **options,
            ) as stream:
                message = stream.get_final_message()
        except anthropic.AnthropicError as e:
            raise translate_error(e) from e
        except ValueError as e:
            raise LLMError("transient", f"Claude sent a response that could not be read: {e}") from e

        stop = _STOPS.get(message.stop_reason or "")
        if stop is None:
            raise LLMError("transient", f"Claude stopped unexpectedly ({message.stop_reason})")
        # A response that broke off is thrown away, not built upon
        if stop in ("done", "tools"):
            self.messages.append({"role": "assistant", "content": replayable(message.content)})

        return Turn(
            stop=stop,
            text="".join(b.text for b in message.content if b.type == "text"),
            tool_calls=[
                ToolCall(id=b.id, name=b.name, arguments=dict(b.input))
                if isinstance(b.input, dict)
                else ToolCall(id=b.id, name=b.name, arguments={}, invalid="arguments are not an object")
                for b in message.content if b.type == "tool_use"
            ] if stop == "tools" else [],
            usage=self._read_usage(message),
            model=message.model,
        )

    def _read_usage(self, message) -> Usage:
        """
        Sum every attempt. When a request was declined and another model took
        over, `iterations` lists each attempt and what it used; the top-level
        numbers only cover the last one.
        """
        attempts = [
            a for a in (getattr(message.usage, "iterations", None) or [])
            if getattr(a, "model", None)
        ] or [message.usage]
        total = Usage()
        for attempt in attempts:
            cached = attempt.cache_read_input_tokens or 0
            written = attempt.cache_creation_input_tokens or 0
            usage = Usage(
                input=(attempt.input_tokens or 0) + cached + written,
                cached=cached,
                cache_write=written,
                output=attempt.output_tokens or 0,
            )
            usage.cost_usd = cost_usd(
                getattr(attempt, "model", None) or message.model, usage, self.backend.settings.prices
            )
            total.add(usage)
        details = getattr(message.usage, "output_tokens_details", None)
        total.reasoning = getattr(details, "thinking_tokens", 0) or 0
        return total


def replayable(content: List[Any]) -> List[Any]:
    """
    The blocks to send back. If another model took over mid-answer, the first
    model's thinking and tool calls before the switch must be left out.
    """
    switches = [i for i, block in enumerate(content) if block.type == "fallback"]
    if not switches:
        return list(content)
    return [
        block for i, block in enumerate(content)
        if i >= switches[-1] or block.type in ("text", "fallback")
    ]
