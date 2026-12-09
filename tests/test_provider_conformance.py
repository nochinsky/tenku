"""Golden real-format Chat Completions fixtures: SSE edge cases, model quirks & future model generations."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from tenku.runtime import providers


def _dummy_agent(model: str, api_base: str = "http://127.0.0.1:8080/v1", items: list | None = None,
                 effort: str = "high") -> SimpleNamespace:
    events: list[tuple[str, dict]] = []
    return SimpleNamespace(
        cfg={"model": model, "api_base": api_base, "reasoning_effort": effort, "stream": True,
             "send_reasoning": "auto"},
        prompt="You are a test agent.",
        items=items or [],
        tools=[{"type": "function", "name": "bash", "description": "run",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                               "required": ["command"]}}],
        meta={"session_id": "00000000000040008000000000000001"},
        _on_stream=lambda k, d: events.append((k, d)),
        _events=events,
    )


def test_chat_stream_handles_split_tool_args_and_keeps_a_servers_tool_call_fields():
    chunks = [
        b": keepalive comment\n",
        b"data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "step 1 "}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_gem_1", "type": "function",
            "function": {"name": "ba", "arguments": '{"com'},
            "extra_content": {"google": {"thought_signature": "sig-xyz"}},
        }]}}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{
            "index": 0, "function": {"name": "sh", "arguments": 'mand": "ls"}'},
        }]}, "finish_reason": "tool_calls"}]}).encode() + b"\n\n",
        b"data: " + json.dumps({"choices": [], "usage": {
            "prompt_tokens": 1200, "completion_tokens": 45,
            "prompt_tokens_details": {"cached_tokens": 900},
        }}).encode() + b"\n\n",
        b"data: [DONE]\n\n",
    ]
    agent = _dummy_agent("some-model")
    out = providers.Chat().read_stream(io.BytesIO(b"".join(chunks)), agent)
    msg = out["output"]
    assert msg["reasoning_content"] == "step 1 "
    tc = msg["tool_calls"][0]
    assert tc["function"]["name"] == "bash" and tc["function"]["arguments"] == '{"command": "ls"}'
    assert tc["extra_content"]["google"]["thought_signature"] == "sig-xyz"
    assert out["usage"]["input_tokens_details"]["cached_tokens"] == 900 and "cost_usd" not in out["usage"]


def test_chat_stream_raises_on_mid_stream_vendor_error_or_truncated_eof():
    agent = _dummy_agent("deepseek-v4-pro")
    with pytest.raises(providers.StreamFailure):
        providers.Chat().read_stream(io.BytesIO(b'data: {"error": {"code": "overloaded", "message": "busy"}}\n\n'),
                                     agent)
    with pytest.raises(providers.StreamInterrupted):
        providers.Chat().read_stream(io.BytesIO(b'data: {"choices": [{"delta": {"content": "half"}}]}\n\n'), agent)


def test_future_model_generations_preserve_capabilities_without_hardcoded_bumps():
    # DeepSeek V5, Kimi K4, GLM-6, Qwen5, MiniMax M4 automatically get interleaved reasoning
    for slug in ("deepseek-v5-pro", "kimi-k4", "glm-6", "qwen5-max", "minimax-m4"):
        send_r, _ = providers._chat_sends_reasoning("auto", slug)
        assert send_r is True, f"expected interleaved reasoning for {slug}"


def test_mistral_normalizes_tool_ids_and_bridges_tool_to_user_turn():
    items = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_very_long_responses_id|with|pipes_123456", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]},
        {"role": "tool", "tool_call_id": "call_very_long_responses_id|with|pipes_123456", "content": "ok"},
        {"role": "user", "content": "[harness] turn 1"},
    ]
    agent = _dummy_agent("mistral-large-4", items=items)
    body = providers.Chat().body(agent)
    msgs = body["messages"]
    tc_id = msgs[2]["tool_calls"][0]["id"]
    assert len(tc_id) == 9 and tc_id.isalnum()
    assert msgs[3]["tool_call_id"] == tc_id
    # Mistral requires an assistant turn between tool and user
    assert msgs[4] == {"role": "assistant", "content": "Done."} and msgs[5]["role"] == "user"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
@pytest.mark.parametrize("model", ["qwen3.8-max", "qwen4-35b", "Qwen/Qwen3-Coder-30B", "gpt-oss-120b"])
def test_chat_preserves_the_selected_effort(effort, model):
    assert providers.Chat().body(_dummy_agent(model, effort=effort))["reasoning_effort"] == effort


def test_chat_request_extra_remains_an_explicit_override():
    agent = _dummy_agent("qwen3.8-max", "http://127.0.0.1:8000/v1", effort="high")
    agent.cfg["request_extra"] = {"reasoning_effort": "low"}
    assert providers.Chat().body(agent)["reasoning_effort"] == "low"
