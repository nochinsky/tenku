"""A completed upstream request without an answer must not finish the person's turn."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeChat, _Server, _sse
from fakes import load_runtime, make_session, meta, send_json, transcript


@pytest.fixture(params=["chat-null", "chat-space", "chat-thinking", "chat-json"])
def upstream(request):
    empty = {"chat-null": {}, "chat-space": {"content": " \n\t"},
             "chat-thinking": {"reasoning": "Still thinking."}, "chat-json": ("json", {})}[request.param]
    return (FakeChat, empty, {"content": "Finished."}, {"tool_calls": [("bash", {"command": "echo checked"})]},
            {"model": "local-model"}, "messages")


def agent_for(tmp_path, srv, config):
    h = make_session(tmp_path, srv.url, **config)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    return h, mod.Agent(h)


def context(request, key):
    return request[key]


def test_empty_reply_after_a_tool_retries_the_same_context_and_keeps_usage(tmp_path, upstream):
    factory, empty, final, tool, config, key = upstream
    srv = factory([tool, empty, final])
    try:
        h, agent = agent_for(tmp_path, srv, config)
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3
    assert context(srv.requests[1], key) == context(srv.requests[2], key)
    saved = meta(h)
    assert saved["status"] == "done" and saved["finish_summary"] == "Finished."
    assert saved["bash_calls"] == 1 and saved["model_calls"] == 3
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    calls = [e for e in journal if e["kind"] == "model_call"]
    assert saved["output_tokens"] == sum(e["output_tokens"] for e in calls)
    assert [e["text"] for e in journal if e["kind"] == "assistant"] == ["Finished."]


@pytest.mark.parametrize("interactive", [False, True])
def test_three_empty_replies_fail_instead_of_reporting_success(tmp_path, upstream, interactive):
    factory, empty, final, tool, config, key = upstream
    srv = factory([tool, empty, empty, empty, final])
    try:
        h, agent = agent_for(tmp_path, srv, config)
        if interactive:
            agent.start()
            status, summary = agent.submit("check this")
            assert status == "error" and "no final answer" in summary
        else:
            assert agent.run() == 1
    finally:
        srv.close()
    assert len(srv.requests) == 4
    assert context(srv.requests[1], key) == context(srv.requests[2], key) == context(srv.requests[3], key)
    saved = meta(h)
    assert saved["status"] == "error" and "3 consecutive responses" in saved["finish_summary"]
    assert saved["bash_calls"] == 1 and saved["model_calls"] == 4
    assert "Finished." not in json.dumps(transcript(h))


def test_another_tool_resets_the_empty_reply_count(tmp_path):
    srv = FakeChat([{}, {}, {"tool_calls": [("bash", {"command": "echo checked"})]},
                    {}, {}, {"content": "Finished."}])
    try:
        h, agent = agent_for(tmp_path, srv, {})
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 6 and meta(h)["bash_calls"] == 1
    assert meta(h)["finish_summary"] == "Finished."


@pytest.mark.parametrize("kind", ["chat-json", "chat-stream", "chat-filter-json", "chat-filter-stream"])
def test_explicit_refusals_are_not_retried_as_empty_replies(tmp_path, kind):
    finish = "content_filter" if "filter" in kind else "stop"
    delta = {} if "filter" in kind else {"refusal": "Declined."}

    def respond(handler, k, body):
        if kind.endswith("json"):
            send_json(handler, 200, {"choices": [{"finish_reason": finish,
                                                 "message": {"role": "assistant", "content": None, **delta}}]})
        else:
            _sse(handler, [(None, {"choices": [{"delta": delta, "finish_reason": finish}]}), (None, "[DONE]")])

    srv = _Server(respond)
    try:
        h, agent = agent_for(tmp_path, srv, {})
        agent.start()
        status, summary = agent.submit("check this")
    finally:
        srv.close()
    assert len(srv.requests) == 1 and status == "stopped_refusal" and "declined" in summary
    assert meta(h)["status"] == "stopped_refusal"
