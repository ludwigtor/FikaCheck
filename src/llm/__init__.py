"""LLM backends. Everything outside this package is vendor-neutral."""

from src.config import API_KEY_VARS, AISettings, env
from src.llm.base import (  # noqa: F401
    Conversation,
    LLMBackend,
    LLMError,
    ToolCall,
    ToolResult,
    Turn,
    Usage,
)


def create_backend(settings: AISettings) -> LLMBackend:
    """The backend for `ai.provider`. The vendor SDK is only imported when used."""
    key_var = API_KEY_VARS[settings.provider]
    if not env(key_var):
        raise LLMError("config", f"{key_var} is not set, and ai.provider is '{settings.provider}'")
    if settings.provider == "anthropic":
        from src.llm.anthropic_backend import AnthropicBackend
        return AnthropicBackend(settings)
    from src.llm.openai_backend import OpenAIBackend
    return OpenAIBackend(settings)
