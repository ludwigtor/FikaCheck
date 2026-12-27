"""The real OpenAI SDK against a fake server: checks what goes over the wire."""

import json

import openai
import pytest

from src.config import AISettings
from src.llm.base import LLMError, ToolResult
from src.llm.openai_backend import OpenAIBackend
from src.prompts import ANSWER_SCHEMA
from src.repo_tools import READ_FILE

PATH = "/v1/responses"


def response(*output, status="completed", **extra):
    return {
        "id": "resp_1", "object": "response", "created_at": 1, "status": status, "model": "gpt-6.2-sol",
        "output": list(output), "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {
            "input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
            "input_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 100},
            "output_tokens_details": {"reasoning_tokens": 40},
        },
        **extra,
    }


def message(text):
    return {
        "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "sealed"}


def call(arguments):
    return {
        "type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "read_file",
        "arguments": arguments, "status": "completed",
    }


@pytest.fixture
def backend(server):
    client = openai.OpenAI(api_key="test", base_url=f"{server.url}/v1", max_retries=0)
    return OpenAIBackend(AISettings("openai", "gpt-6.2-sol"), client)


def start(backend):
    talk = backend.start("rules", [READ_FILE], ANSWER_SCHEMA)
    talk.send("review this")
    return talk


def test_a_whole_conversation(server, backend):
    server.on("POST", PATH, response(REASONING, call('{"path": "a.py", "start_line": 1}')))
    server.on("POST", PATH, response(message('{"issues": []}')))
    talk = start(backend)

    turn = talk.step("required")
    assert turn.stop == "tools" and turn.tool_calls[0].arguments == {"path": "a.py", "start_line": 1}
    talk.add_tool_results([ToolResult("call_1", "contents")])
    turn = talk.step("none")
    assert (turn.stop, turn.text) == ("done", '{"issues": []}')

    first, second = (r["body"] for r in server.calls("POST", PATH))
    assert first["store"] is False
    assert first["tool_choice"] == "required" and second["tool_choice"] == "none"
    assert first["reasoning"] == {"effort": "medium"}
    assert first["tools"][0]["name"] == "read_file" and first["tools"][0]["strict"] is True
    assert first["text"]["format"]["schema"] == ANSWER_SCHEMA
    # Everything already sent is sent again unchanged, then the new parts
    assert second["input"][: len(first["input"])] == first["input"]
    added = second["input"][len(first["input"]):]
    assert [item["type"] for item in added] == ["reasoning", "function_call", "function_call_output"]
    assert added[0]["encrypted_content"] == "sealed"


def test_usage_and_cost(server, backend):
    server.on("POST", PATH, response(message("{}")))
    usage = start(backend).step().usage
    assert (usage.input, usage.cached, usage.cache_write, usage.output, usage.reasoning) == (1000, 600, 100, 100, 40)
    # 300 at $2, 600 at $0.10, 100 at $2.50, 100 out at $10
    assert usage.cost_usd == pytest.approx((600 + 60 + 250 + 1000) / 1e6)


def test_models_that_cannot_be_forced_are_asked_instead(server, backend):
    refusal = {"error": {"message": "tool_choice 'required' is not supported", "param": "tool_choice", "code": None}}
    server.on("POST", PATH, refusal, status=400)
    server.on("POST", PATH, response(message("{}")))
    assert start(backend).step("required").stop == "done"
    assert start(backend).step("required").stop == "done"
    assert [r["body"]["tool_choice"] for r in server.calls("POST", PATH)] == ["required", "auto", "auto"]


@pytest.mark.parametrize("status, code, kind", [
    (401, "invalid_api_key", "config"),
    (404, "model_not_found", "config"),
    (400, "model_not_found", "config"),
    (429, "insufficient_quota", "config"),
    (429, "rate_limit_exceeded", "transient"),
    (500, None, "transient"),
    (400, "invalid_value", "permanent"),
])
def test_errors_are_sorted(server, backend, status, code, kind):
    server.on("POST", PATH, {"error": {"message": "no", "code": code}}, status=status)
    with pytest.raises(LLMError) as caught:
        start(backend).step()
    assert caught.value.kind == kind


def test_no_answer_from_the_server_is_transient(backend, server):
    client = openai.OpenAI(api_key="test", base_url="http://127.0.0.1:9/v1", max_retries=0)
    backend.client = client
    with pytest.raises(LLMError) as caught:
        start(backend).step()
    assert caught.value.kind == "transient"


def test_cut_off_and_refused_answers(server, backend):
    server.on("POST", PATH, response(message("{"), status="incomplete", incomplete_details={"reason": "max_output_tokens"}))
    assert start(backend).step().stop == "length"
    refusal = message("")
    refusal["content"] = [{"type": "refusal", "refusal": "no"}]
    server.routes.clear()
    server.on("POST", PATH, response(refusal))
    assert start(backend).step().stop == "refused"


def test_broken_arguments_are_flagged_not_raised(server, backend):
    server.on("POST", PATH, response(call('{"path": ')))
    turn = start(backend).step()
    assert turn.stop == "tools" and turn.tool_calls[0].invalid


def test_a_plain_question_has_no_tools(server, backend):
    server.on("POST", PATH, response(message("Hello")))
    assert backend.complete("system", "hi").text == "Hello"
    body = server.calls("POST", PATH)[0]["body"]
    assert "tools" not in body and "tool_choice" not in body and "text" not in body
    assert json.dumps(body["input"]).count("system") == 1
