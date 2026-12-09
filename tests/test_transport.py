"""Streaming, failures inside a stream and the server's key, against fake servers."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler

import pytest

from fakes import FakeModel, call, chat_message, say, load_runtime, make_session, meta, send_sse, stream_chunks
from test_runtime import serve


def finish_chunks():
    return [*stream_chunks(chat_message([say("ok")]), {"prompt_tokens": 10, "completion_tokens": 1}), "[DONE]"]


def test_requests_stream_with_usage_and_no_key_is_sent_without_one(tmp_path):
    srv = FakeModel([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert all(r["stream"] is True and r["stream_options"] == {"include_usage": True} for r in srv.requests)
    assert srv.paths == ["/v1/chat/completions"] * 2
    assert not any("authorization" in {k.lower() for k in hd} for hd in srv.headers)   # a local server needs none


def test_stream_off_sends_plain_requests(tmp_path):
    srv = FakeModel([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, stream=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["stream"] is False and "stream_options" not in srv.requests[0]


def test_the_servers_key_and_output_cap_are_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("TENKU_TEST_KEY", "key-1")
    srv = FakeModel([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, api_key_env="TENKU_TEST_KEY", max_output_tokens=500)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.headers[0]["Authorization"] == "Bearer key-1" and srv.requests[0]["max_tokens"] == 500


@pytest.mark.parametrize("code, retried", [("server_error", True), ("invalid_request_error", False)])
def test_failure_inside_the_stream(tmp_path, code, retried):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            if len(hits) == 1:
                send_sse(self, [{"choices": [{"index": 0, "delta": {"content": "Hal"}}]},
                                {"error": {"code": code, "message": "x"}}])
            else:
                send_sse(self, finish_chunks())

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        rc = mod.Agent(h).run()
    finally:
        server.shutdown()
        server.server_close()
    if retried:
        assert rc == 0 and len(hits) == 2 and meta(h)["status"] == "done"
    else:
        assert rc == 1 and len(hits) == 1 and meta(h)["status"] == "error"


def test_a_stream_that_ends_early_is_retried(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            chunks = finish_chunks()
            send_sse(self, chunks[:1] if len(hits) == 1 else chunks)       # first stream: no finish, no [DONE]

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2 and meta(h)["model_calls"] == 1


def test_a_stream_without_content_type_is_read_as_a_stream(tmp_path):
    """Some servers and proxies answer a streamed request with 200, no Content-Type header and an SSE body."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_sse(self, finish_chunks(), content_type=None)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert meta(h)["status"] == "done" and meta(h)["model_calls"] == 1


def test_an_unreadable_response_is_retried_once_then_reported(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            data = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2
    assert meta(h)["status"] == "error" and "could not be parsed" in meta(h)["finish_summary"]


def test_an_https_request_reaches_the_network_on_every_python():
    # Every request to a real service is HTTPS. A closed local port must give a connection error, not a failure of
    # the handler itself (Python 3.12 removed what it once passed on: every HTTPS call failed there).
    import socket
    import httpx2
    from tenku.runtime import net
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"https://127.0.0.1:{port}/v1/chat/completions"
    with net.client(url, 5, net.SocketTracker(None)) as http, pytest.raises(httpx2.TransportError) as failed:
        http.post(url)
    assert isinstance(net.translate(failed.value), ConnectionRefusedError)
