"""The real Anthropic SDK against a fake server: checks what goes over the wire."""

import json

import anthropic
import pytest

from src.config import AISettings
from src.llm.anthropic_backend import FALLBACK_BETA, AnthropicBackend
from src.llm.base import LLMError, ToolResult
from src.prompts import ANSWER_SCHEMA
from src.repo_tools import READ_FILE

PATH = "/v1/messages"
THINKING = {"type": "thinking", "thinking": "", "signature": "sealed"}
TEXT = {"type": "text", "text": '{"issues": []}'}
TOOL = {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a.py", "start_line": 1}}


def stream(*blocks, stop="end_turn", model="claude-opus-5-6", usage=None):
    """The events a streamed response consists of."""
    usage = {"input_tokens": 300, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 100, **(usage or {})}
    events = [("message_start", {"message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {**usage, "output_tokens": 1},
    }})]
    for i, block in enumerate(blocks):
        opened, delta = dict(block), None
        if block["type"] == "text":
            opened["text"], delta = "", {"type": "text_delta", "text": block["text"]}
        elif block["type"] == "tool_use":
            opened["input"], delta = {}, {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        elif block["type"] == "thinking":
            opened["signature"], delta = "", {"type": "signature_delta", "signature": block["signature"]}
        events.append(("content_block_start", {"index": i, "content_block": opened}))
        if delta:
            events.append(("content_block_delta", {"index": i, "delta": delta}))
        events.append(("content_block_stop", {"index": i}))
    events.append(("message_delta", {
        "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {**usage, "output_tokens": 100},
    }))
    events.append(("message_stop", {}))
    return "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events)


SSE = {"Content-Type": "text/event-stream"}


@pytest.fixture
def make(server):
    def build(model="claude-opus-5-6", **settings):
        client = anthropic.Anthropic(api_key="test", base_url=server.url, max_retries=0)
        return AnthropicBackend(AISettings("anthropic", model, **settings), client)
    return build


def start(backend):
    talk = backend.start("rules", [READ_FILE], ANSWER_SCHEMA)
    talk.send("review this")
    return talk


def test_a_whole_conversation(server, make):
    server.on("POST", PATH, stream(THINKING, TOOL, stop="tool_use"), headers=SSE)
    server.on("POST", PATH, stream(TEXT), headers=SSE)
    talk = start(make())

    turn = talk.step("required")
    assert turn.stop == "tools" and turn.tool_calls[0].arguments == {"path": "a.py", "start_line": 1}
    talk.add_tool_results([ToolResult("toolu_1", "not found", is_error=True)])
    talk.send("answer now")
    turn = talk.step("none")
    assert (turn.stop, turn.text) == ("done", '{"issues": []}')

    first, second = (r["body"] for r in server.calls("POST", PATH))
    # Current models answer 400 to a forced tool call and to sampling settings
    assert first["tool_choice"] == {"type": "auto"} and second["tool_choice"] == {"type": "none"}
    assert not {"temperature", "top_p", "top_k", "thinking"} & set(first)
    assert first["output_config"] == {
        "effort": "medium", "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
    }
    assert first["tools"][0]["input_schema"] == READ_FILE["parameters"]
    assert first["cache_control"] == {"type": "ephemeral"}
    # History only grows. Changing it invalidates Claude's thinking blocks.
    for key in ("system", "tools", "output_config"):
        assert first[key] == second[key]
    assert second["messages"][0] == first["messages"][0]
    assistant, user = second["messages"][1:]
    assert [b["type"] for b in assistant["content"]] == ["thinking", "tool_use"]
    assert assistant["content"][0]["signature"] == "sealed"
    assert [b["type"] for b in user["content"]] == ["tool_result", "text"]
    assert user["content"][0]["is_error"] is True


def test_usage_and_cost(server, make):
    server.on("POST", PATH, stream(TEXT), headers=SSE)
    usage = start(make()).step().usage
    # Anthropic reports uncached, cached and written separately
    assert (usage.input, usage.cached, usage.cache_write, usage.output) == (1000, 600, 100, 100)
    assert usage.cost_usd == pytest.approx((300 * 4 + 600 * 0.2 + 100 * 5 + 100 * 20) / 1e6)


def test_every_attempt_is_paid_for_when_another_model_takes_over(server, make):
    attempt = {"input_tokens": 1000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 100}
    usage = {"iterations": [
        {"type": "message", "model": "claude-opus-5-6", **attempt},
        {"type": "fallback_message", "model": "claude-opus-4-8", **attempt},
    ]}
    switch = {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}}
    server.on("POST", PATH, stream(THINKING, switch, TOOL, stop="tool_use", model="claude-opus-4-8", usage=usage), headers=SSE)
    talk = start(make())
    turn = talk.step()
    assert turn.model == "claude-opus-4-8"
    assert turn.usage.cost_usd == pytest.approx((1000 * 4 + 100 * 20 + 1000 * 5 + 100 * 25) / 1e6)
    # The first model's thinking must not be sent back, the marker must
    assert [b.type for b in talk.messages[1]["content"]] == ["fallback", "tool_use"]


@pytest.mark.parametrize("model, settings, expected", [
    ("claude-opus-5-6", {}, True),
    ("claude-sonnet-5-6", {}, True),
    ("claude-haiku-5-5", {}, False),
    ("claude-opus-5-6", {"refusal_fallback": False}, False),
])
def test_refusal_fallback_is_only_sent_where_it_works(server, make, model, settings, expected):
    server.on("POST", PATH, stream(TEXT, model=model), headers=SSE)
    start(make(model, **settings)).step()
    request = server.calls("POST", PATH)[0]
    assert (request["body"].get("fallbacks") == "default") is expected
    beta = {k.lower(): v for k, v in request["headers"].items()}.get("anthropic-beta", "")
    assert (FALLBACK_BETA in beta) is expected


@pytest.mark.parametrize("reason, stop", [
    ("max_tokens", "length"), ("refusal", "refused"), ("schema_enforcement_failed", "bad_schema"),
])
def test_tools_never_run_from_a_response_that_broke_off(server, make, reason, stop):
    server.on("POST", PATH, stream(TOOL, stop=reason), headers=SSE)
    talk = start(make())
    turn = talk.step()
    assert turn.stop == stop and not turn.tool_calls
    assert len(talk.messages) == 1  # nor is it built upon


@pytest.mark.parametrize("status, error, kind", [
    (401, "authentication_error", "config"),
    (402, "billing_error", "config"),
    (404, "not_found_error", "config"),
    (429, "rate_limit_error", "transient"),
    (529, "overloaded_error", "transient"),
    (400, "invalid_request_error", "permanent"),
])
def test_errors_are_sorted(server, make, status, error, kind):
    server.on("POST", PATH, {"type": "error", "error": {"type": error, "message": "no"}}, status=status)
    with pytest.raises(LLMError) as caught:
        start(make()).step()
    assert caught.value.kind == kind
