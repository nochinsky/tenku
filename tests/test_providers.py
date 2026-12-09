"""The Chat Completions API: what is sent, what comes back, and the quirks of the models served through it."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta, transcript
from tenku import session
from tenku.runtime import providers


def chat_session(tmp_path, url, **cfg):
    return make_session(tmp_path, url + "/v1", **{"model": "some/model", **cfg})


def test_chat_loop_streams_tool_calls_and_keeps_reasoning_out_of_requests(tmp_path):
    srv = FakeChat([{"reasoning": "let me look", "content": "Checking.", "tool_calls": [("bash", {"command": "echo hi"})]},
                    {"content": "said hi"}])
    try:
        h = chat_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.paths[0] == "/v1/chat/completions"
    first = srv.requests[0]
    assert first["messages"][0]["role"] == "system" and first["stream_options"] == {"include_usage": True}
    assert first["tools"][0] == {"type": "function", "function": {"name": "bash", "description": first["tools"][0]["function"]["description"],
                                                                  "parameters": first["tools"][0]["function"]["parameters"]}}
    second = srv.requests[1]["messages"]
    assistant = second[2]
    assert assistant["role"] == "assistant" and assistant["content"] == "Checking." and "reasoning_content" not in assistant
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"command": "echo hi"}
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == assistant["tool_calls"][0]["id"] and "hi" in second[3]["content"]
    stored = [i for i in transcript(h) if i.get("role") == "assistant"][0]
    assert stored["reasoning_content"] == "let me look"           # kept in the transcript, not sent back by default
    m = meta(h)
    assert m["status"] == "done" and m["cached_tokens"] == 1600 and m["reasoning_tokens"] == 10


def test_chat_service_that_ignores_stream_still_works(tmp_path):
    srv = FakeChat([("json", {"content": "json ok"})])
    try:
        h = chat_session(tmp_path, srv.url, request_extra={"reasoning": {"effort": "low"}})
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "json ok" and srv.requests[0]["reasoning"] == {"effort": "low"}


def test_chat_transcript_helpers():
    p = providers.Chat()
    assert p.user([{"type": "input_text", "text": "hi"}]) == {"role": "user", "content": "hi"}
    img = p.user([{"type": "input_text", "text": "see"}, {"type": "input_image", "image_url": "data:image/png;base64,QQ=="}])
    assert img["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}
    items = [{"role": "assistant", "content": None, "reasoning_content": "r",
              "tool_calls": [{"id": "a", "function": {}}, {"id": "b", "function": {}}]}, p.tool_result("a", "ok"), img]
    assert p.open_calls(items) == ["b"] and p.strip_images(items) == 1 and p.strip_reasoning(items) == 1


def test_chat_repairs_tool_calls_without_a_result():
    c = providers.Chat()
    msgs = [{"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "ok"}, {"role": "user", "content": "next"}]
    assert c.pair_calls(msgs, "none") == 1 and msgs[1] == {"role": "tool", "tool_call_id": "b", "content": "none"}
    assert c.open_calls(msgs) == []


def test_overloaded_and_rate_limited_calls_are_retried(tmp_path):
    srv = FakeChat([("error", 503, {"error": {"message": "Loading model", "type": "unavailable_error"}}),
                    ("error", 429, {"error": {"message": "slow down", "code": "rate_limit_exceeded"}}),
                    {"content": "ok"}])
    try:
        h = chat_session(tmp_path, srv.url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and meta(h)["throttle_waits"] == 2


def test_a_refusal_ends_the_interactive_turn_with_an_explanation(tmp_path):
    srv = FakeChat([{"content": "", "finish": "content_filter"}])
    try:
        h = chat_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, reply = agent.submit("hello")
    finally:
        srv.close()
    assert status == "stopped_refusal" and "declined" in reply


def test_a_refusal_stops_the_run_and_nothing_from_it_is_kept_or_run(tmp_path):
    srv = FakeChat([{"tool_calls": [("bash", {"command": "true"})]},
                    {"tool_calls": [("bash", {"command": "touch refused"})], "finish": "content_filter"},
                    {"content": "never asked"}])
    try:
        h = chat_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2
    assert not (tmp_path / "work" / "refused").exists() and "touch refused" not in json.dumps(transcript(h))
    assert meta(h)["status"] == "stopped_refusal"


# ---- sessions -------------------------------------------------------------------------------------------------- #
def test_sessions_name_no_api_and_one_made_for_a_cloud_api_cannot_go_on(tmp_path):
    session.save_setting("provider", "anthropic")                  # left by an older Tenku
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert "provider" not in cfg and cfg["api_key_env"] == "TENKU_API_KEY"
    assert isinstance(providers.get(None), providers.Chat) and isinstance(providers.get("openai-chat"), providers.Chat)
    for old in ("openai-responses", "anthropic"):
        with pytest.raises(ValueError, match="no longer supports"):
            providers.get(old)


def test_a_session_without_a_server_says_to_connect_one(tmp_path):
    h = make_session(tmp_path, None)
    assert load_runtime(h).Agent(h).run() == 1
    assert "tenku connect" in meta(h)["finish_summary"]


def test_deepseek_interleaved_thinking_sends_reasoning_content_and_fills_missing_field(tmp_path):
    """DeepSeek thinking models require `reasoning_content` on assistant messages with tool_calls, wherever served."""
    def second_turn(body):
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m or m["content"] is None for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[0]["reasoning_content"] == "step 1"
        return {"tool_calls": [("bash", {"command": "echo two"})]}   # no reasoning emitted on this hop

    def third_turn(body):
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[1]["reasoning_content"] == "" and assistants[1]["content"] == ""
        return {"content": "all done"}

    srv = FakeChat([{"reasoning": "step 1", "tool_calls": [("bash", {"command": "echo one"})]},
                    second_turn, third_turn])
    try:
        h = chat_session(tmp_path, srv.url, model="deepseek-reasoner")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "all done"


def test_a_servers_own_tool_call_fields_go_back_as_they_came(tmp_path):
    """A server may attach fields of its own to tool calls (here a thought signature) and reject the next request
    with HTTP 400 if they are stripped."""
    sig = {"extra_content": {"google": {"thought_signature": "sig-123"}}}

    def verify_signature(body):
        tc = next(m["tool_calls"][0] for m in body["messages"] if m["role"] == "assistant")
        if tc.get("extra_content") != sig["extra_content"]:
            return ("error", 400, {"error": {"message": "Function call is missing a thought_signature"}})
        return {"content": "kept"}

    srv = FakeChat([{"tool_calls": [("bash", {"command": "echo hi"}, sig)]}, verify_signature])
    try:
        h = chat_session(tmp_path, srv.url, model="some/model")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "kept"


def test_mistral_quirks_and_stream_options_fallback(tmp_path):
    def first_rejects_stream_options(body):
        if "stream_options" in body:
            return ("error", 400, {"error": {"message": "Unknown parameter: stream_options"}})
        return {"tool_calls": [("bash", {"command": "echo ok"})]}

    def second_checks_mistral(body):
        assert "stream_options" not in body
        msgs = body["messages"]
        assistant = next(m for m in msgs if m["role"] == "assistant" and m.get("tool_calls"))
        tid = assistant["tool_calls"][0]["id"]
        assert len(tid) == 9 and tid.isalnum()                        # Mistral requires 9-char alphanumeric IDs
        tool_idx = next(i for i, m in enumerate(msgs) if m["role"] == "tool")
        assert msgs[tool_idx]["tool_call_id"] == tid
        assert msgs[tool_idx + 1]["role"] == "assistant"              # Mistral forbids user directly after tool
        return {"content": "mistral ok"}

    srv = FakeChat([first_rejects_stream_options, first_rejects_stream_options, second_checks_mistral])
    try:
        h = chat_session(tmp_path, srv.url, model="mistralai/devstral-2512")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    m = meta(h)
    assert m["finish_summary"] == "mistral ok" and len(srv.requests) == 3


def test_vendor_request_fields_and_thinking_switches():
    p = providers.Chat()

    class Stub:
        prompt = "sys"
        tools = []
        items = [{"role": "user", "content": "hi"},
                 {"role": "assistant", "content": "", "tool_calls": [
                     {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "c1", "content": "ok"}]

        def __init__(self, model, effort="medium"):
            self.cfg = {"api_base": "http://127.0.0.1:8000/v1", "model": model, "reasoning_effort": effort,
                        "send_reasoning": "auto"}

    # reasoning_effort only for the models that take it, and no vendor's thinking switch.
    qw = p.body(Stub("qwen4-35b", "high"))
    assert qw["reasoning_effort"] == "high" and "enable_thinking" not in qw
    glm = p.body(Stub("glm-5", "high"))
    assert "thinking" not in glm and "reasoning_effort" not in glm and glm["messages"][2]["reasoning_content"] == ""
    ds = p.body(Stub("deepseek-v4-pro"))
    assert ds["messages"][2]["reasoning_content"] == ""             # the model's rule, wherever it is served
    assert "reasoning_effort" not in p.body(Stub("some-local-model", "high"))


def test_cancel_cuts_a_request_before_its_headers_arrive(tmp_path):
    """Clicking Stop while a model is still thinking (before HTTP response headers arrive) must abort at once."""
    import http.server
    import threading
    import time

    arrived = threading.Event()
    release = threading.Event()

    class SlowHeaderHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            arrived.set()
            release.wait(30)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHeaderHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        arrived.clear()
        chat_dir = tmp_path / "chat"
        chat_dir.mkdir()
        h_chat = chat_session(chat_dir, f"http://127.0.0.1:{port}/v1", model="qwen3-coder")
        mod = load_runtime(h_chat)
        ag_chat = mod.Agent(h_chat)
        ag_chat.start()

        def cancel_when_arrived(agent):
            assert arrived.wait(5), "request never reached server"
            agent.cancel()

        t = threading.Thread(target=cancel_when_arrived, args=(ag_chat,), daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod.Cancelled):
            ag_chat.submit("think for a long time")
        assert time.monotonic() - t0 < 2.0
        t.join(2)

    finally:
        release.set()
        srv.shutdown()
        srv.server_close()
