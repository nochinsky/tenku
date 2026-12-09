"""Context window: from the server's model list (cached), in the status line and bar; overflow."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

from fakes import FakeModel, call, harness_notes, say, load_runtime, make_session, send_json, transcript
from tenku import session, ui
from test_runtime import serve


def test_the_model_sees_the_window_in_its_status_line(tmp_path):
    srv = FakeModel([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=500000)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    status = [t for t in harness_notes(transcript(h)) if "[harness] turn 1" in t][0]
    assert "context 1,000 / 500,000 tokens" in status


def test_sessions_without_a_window_keep_the_old_status_line(tmp_path):
    srv = FakeModel([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    status = [t for t in harness_notes(transcript(h)) if "[harness] turn 1" in t][0]
    assert "context 1,000 tokens |" in status


def test_new_sessions_take_the_window_the_server_listed(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):                                   # vLLM's list says how long a context it serves
            send_json(self, 200, {"data": [{"id": "qwen-local", "max_model_len": 65536}, {"id": "other"}]})

    server, url = serve(Handler)
    try:
        session.refresh_models("", url + "/v1")
    finally:
        server.shutdown()
        server.server_close()
    cache = json.loads((session.auth.home() / "models.json").read_text())
    assert cache["models"]["qwen-local"]["context_window"] == 65536 and cache["fetched"] > 0
    d = session.create(tmp_path, interactive=True, overrides={"model": "qwen-local"})
    assert json.loads((d / "config.json").read_text())["context_window"] == 65536
    d2 = session.create(tmp_path, interactive=True, overrides={"model": "other"})
    assert json.loads((d2 / "config.json").read_text())["context_window"] is None     # not known, not guessed
    assert session.context_window("unknown-model") is None


def test_an_overflow_ends_the_turn_as_context_full(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_json(self, 400, {"error": {"code": "context_length_exceeded", "type": "invalid_request_error",
                                            "message": "Your input exceeds the context window of this model."}})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, context_window=272000)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, summary = agent.submit("hello")
    finally:
        server.shutdown()
        server.server_close()
    assert status == "context_full" and "272,000" in summary


def test_status_bar_shows_used_over_window(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", context_window=500000, model="qwen-local")
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.meta["last_context_tokens"] = 450000
    assert "context 450.0K/500.0K (90%)" in ui.status_text(agent)
