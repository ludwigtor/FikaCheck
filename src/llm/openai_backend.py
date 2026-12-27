"""OpenAI backend (Responses API)."""

import json
from typing import Any, Dict, List, Optional

import openai
from loguru import logger

from src.config import AISettings, env
from src.llm.base import Conversation, LLMBackend, LLMError, ToolCall, ToolResult, Turn, Usage
from src.pricing import cost_usd


def translate_error(e: Exception) -> LLMError:
    if isinstance(e, LLMError):
        return e
    code = getattr(e, "code", None) or ""
    if code in ("insufficient_quota", "billing_hard_limit_reached"):
        return LLMError("config", f"The OpenAI account is out of credit or over its limit ({code})")
    if code == "model_not_found" or isinstance(e, openai.NotFoundError):
        return LLMError("config", f"OpenAI does not offer this model to your account: {e}")
    if isinstance(e, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return LLMError("config", f"OpenAI rejected the API key: {e}")
    if isinstance(e, (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)):
        return LLMError("transient", f"OpenAI is unavailable or rate limited: {e}")
    return LLMError("permanent", f"OpenAI rejected the request: {e}")


class OpenAIBackend(LLMBackend):
    name = "openai"

    def __init__(self, settings: AISettings, client: Optional[openai.OpenAI] = None):
        self.settings = settings
        self.model = settings.model
        self.client = client or openai.OpenAI(api_key=env("OPENAI_API_KEY"), max_retries=3)
        # Turned off for the process if the model says it can't be forced
        self.can_require_tools = True

    def start(self, system, tools, schema=None) -> "OpenAIConversation":
        return OpenAIConversation(self, system, tools, schema)


class OpenAIConversation(Conversation):
    def __init__(self, backend: OpenAIBackend, system: str, tools: List[Dict], schema: Optional[Dict]):
        self.backend = backend
        # A developer message rather than `instructions`, so it can be cached
        self.items: List[Any] = [{"role": "developer", "content": system}]
        self.options: Dict[str, Any] = {}
        if tools:
            self.options["tools"] = [{"type": "function", "strict": True, **tool} for tool in tools]
        if schema:
            self.options["text"] = {
                "format": {"type": "json_schema", "name": "answer", "strict": True, "schema": schema}
            }

    def send(self, text: str) -> None:
        self.items.append({"role": "user", "content": text})

    def add_tool_results(self, results: List[ToolResult]) -> None:
        for result in results:
            self.items.append({
                "type": "function_call_output",
                "call_id": result.call_id,
                "output": result.content,
            })

    def step(self, tools: str = "auto") -> Turn:
        backend = self.backend
        if tools == "required" and not backend.can_require_tools:
            tools = "auto"
        try:
            response = self._create(tools)
        except openai.BadRequestError as e:
            if tools != "required" or "tool_choice" not in str(e):
                raise translate_error(e) from e
            logger.info(f"{backend.model} can't be forced to use a tool, asking it to instead")
            backend.can_require_tools = False
            return self.step("auto")
        except openai.OpenAIError as e:
            raise translate_error(e) from e

        # Nothing is stored at OpenAI, so the full output (reasoning included)
        # has to be sent back on the next request.
        self.items.extend(response.output)
        return self._to_turn(response)

    def _create(self, tools: str):
        settings = self.backend.settings
        options = dict(self.options)
        if "tools" in options:
            options["tool_choice"] = tools
        if not self.backend.model.startswith("gpt-4"):  # those don't reason
            options["reasoning"] = {"effort": settings.effort}
        return self.backend.client.responses.create(
            model=self.backend.model,
            input=self.items,
            max_output_tokens=settings.max_output_tokens,
            store=False,
            **options,
        )

    def _to_turn(self, response) -> Turn:
        calls = [_read_call(item) for item in response.output if item.type == "function_call"]
        refused = any(
            part.type == "refusal"
            for item in response.output if item.type == "message"
            for part in item.content
        )
        if response.status == "incomplete":
            reason = getattr(response.incomplete_details, "reason", "") or ""
            stop = "length" if reason == "max_output_tokens" else "refused"
        elif response.status == "failed":
            message = getattr(response.error, "message", "") or "no details given"
            raise LLMError("transient", f"OpenAI could not finish the response: {message}")
        elif refused:
            stop = "refused"
        else:
            stop = "tools" if calls else "done"
        return Turn(
            stop=stop,
            text=response.output_text or "",
            tool_calls=calls if stop == "tools" else [],
            usage=self._read_usage(response),
            model=response.model or self.backend.model,
        )

    def _read_usage(self, response) -> Usage:
        raw = response.usage
        if raw is None:
            return Usage()
        details = raw.input_tokens_details
        usage = Usage(
            input=raw.input_tokens or 0,
            cached=getattr(details, "cached_tokens", 0) or 0,
            cache_write=getattr(details, "cache_write_tokens", 0) or 0,
            output=raw.output_tokens or 0,
            reasoning=getattr(raw.output_tokens_details, "reasoning_tokens", 0) or 0,
        )
        usage.cost_usd = cost_usd(self.backend.model, usage, self.backend.settings.prices)
        return usage


def _read_call(item) -> ToolCall:
    try:
        arguments = json.loads(item.arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("not an object")
        return ToolCall(id=item.call_id, name=item.name, arguments=arguments)
    except ValueError as e:
        return ToolCall(id=item.call_id, name=item.name, arguments={}, invalid=str(e))
