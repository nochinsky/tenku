"""What a local server (llama.cpp) refuses that a cloud API takes, and what must not leave a session stuck: a tool
call whose arguments the model wrote badly, a conversation larger than the server's context, text that is not
valid Unicode. And its progress reading a long prompt, which keeps the connection alive and is shown."""
from __future__ import annotations

import io
import json

import pytest
from rich.console import Console

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta, transcript
from tenku import ui

MODEL = "qwen4-35b"
BAD_ARGS = {"error": {"code": 500, "type": "server_error", "message": "Failed to parse tool call arguments as JSON: "
                      "[json.exception.parse_error.101] parse error at line 1, column 16: syntax error"}}


def strict(reply):
    """A server that, like llama.cpp, refuses a conversation with a tool call whose arguments are not an object."""
    def answer(body):
        for m in body["messages"]:
            for c in m.get("tool_calls") or []:
                try:
                    ok = isinstance(json.loads(c["function"]["arguments"]), dict)
                except ValueError:
                    ok = False
                if not ok:
                    return ("error", 500, BAD_ARGS)
        return reply(body) if callable(reply) else reply
    return answer


def session(tmp_path, url, **cfg):
    return make_session(tmp_path / "s", url + "/v1", provider="openai-chat", model=MODEL, pricing_per_token=None,
                        request_max_retries=0, stream_max_retries=0, **cfg)


@pytest.mark.parametrize("args", ['{"command": "ls', "[1, 2]"])
def test_a_badly_written_tool_call_does_not_block_the_session(tmp_path, args):
    srv = FakeChat([strict({"tool_calls": [("bash", args)]}), strict({"content": "done"})])
    try:
        h = session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    items = transcript(h)
    assert [c["function"]["arguments"] for i in items for c in i.get("tool_calls") or []] == ["{}"]
    result = next(i["content"] for i in items if i.get("role") == "tool")
    assert "nothing was run" in result and "Received: " + (args if args.startswith("{") else "[1, 2]") in result
    assert meta(h)["status"] == "done" and len(srv.requests) == 2           # never refused


def test_a_session_already_stuck_on_one_is_repaired(tmp_path):
    srv = FakeChat([strict({"content": "done"})] * 2)
    try:
        h = session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items = [{"role": "user", "content": "list the files"},
                       {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "bash", "arguments": '{"command": "ls'}}]},
                       {"role": "tool", "tool_call_id": "c1", "content": "bash: arguments are not valid JSON"}]
        agent.save_transcript()
        assert agent.submit("go on")[0] == "replied"
    finally:
        srv.close()
    sent = [c["function"]["arguments"] for r in srv.requests for m in r["messages"] for c in m.get("tool_calls") or []]
    assert sent == ['{"command": "ls', "{}"]                                 # refused once, then repaired
    assert transcript(h)[1]["tool_calls"][0]["function"]["arguments"] == "{}"


def test_a_request_the_server_cannot_read_is_not_tried_again(tmp_path):
    srv = FakeChat([strict({"content": "done"})] * 3)
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", provider="openai-chat", model=MODEL, pricing_per_token=None)
        agent = load_runtime(h).Agent(h)                              # the default retries
        agent.start()
        agent.items = [{"role": "user", "content": "hi"},
                       {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "bash", "arguments": "[1]"}}]},
                       {"role": "tool", "tool_call_id": "c1", "content": "bash: arguments must be a JSON object"}]
        assert agent.submit("go on")[0] == "replied"
    finally:
        srv.close()
    assert len(srv.requests) == 2                                     # refused once, repaired, answered


def test_a_conversation_larger_than_a_local_servers_context_is_said_to_be_full(tmp_path):
    srv = FakeChat([("error", 400, {"error": {"code": 400, "type": "exceed_context_size_error", "n_ctx": 32768,
                                              "message": "request (40161 tokens) exceeds the available context "
                                                         "size (32768 tokens), try increasing it"}})])
    try:
        h = session(tmp_path, srv.url, context_window=32768)
        load_runtime(h).Agent(h).run()
    finally:
        srv.close()
    assert meta(h)["status"] == "context_full"


def test_text_that_is_not_valid_unicode_is_sent_as_a_replacement(tmp_path):
    srv = FakeChat([{"content": "hello"}])
    try:
        h = session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items = [{"role": "user", "content": "files: caf\udce9.txt, naïve"}]   # a name that is not UTF-8
        agent.call_model()
    finally:
        srv.close()
    assert srv.requests[0]["messages"][-1]["content"] == "files: caf?.txt, naïve"


def test_a_message_that_is_not_valid_unicode_is_kept_without_the_bad_character(tmp_path):
    srv = FakeChat([{"content": "hello"}])
    try:
        h = session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("look at caf\udce9.txt")[0] == "replied"
    finally:
        srv.close()
    assert transcript(h)[0]["content"] == "look at caf?.txt"
    assert "caf?.txt" in (h / "log" / "journal.jsonl").read_text()


@pytest.mark.parametrize("on", [True, None])
def test_a_llamacpp_server_is_asked_for_its_progress(tmp_path, on):
    srv = FakeChat([{"content": "hello", "progress": [{"total": 9000, "cache": 1000, "processed": 5000}]}])
    seen = []
    try:
        h = session(tmp_path, srv.url, server_progress=on)
        agent = load_runtime(h).Agent(h)
        agent.observer = lambda kind, d: seen.append(d["data"]) if d.get("event") == "prompt.progress" else None
        assert agent.run() == 0
    finally:
        srv.close()
    assert srv.requests[0].get("return_progress") is on
    assert seen == [{"total": 9000, "cache": 1000, "processed": 5000}]     # read whenever a server sends it


def test_the_progress_is_shown_while_the_server_reads():
    r = ui.Renderer(Console(file=io.StringIO(), force_terminal=False, width=100))
    r.server = "127.0.0.1"
    r("model_call", {"turn": 1})
    r("stream", {"event": "prompt.progress", "data": {"total": 9000, "cache": 1000, "processed": 5000}})
    assert r.doing() == "Reading the conversation · 50% of 8.0K tokens"
    r("stream", {"event": "response.reasoning_summary_part.added", "data": {}})
    assert not r.doing().startswith("Reading")                          # it has started answering
