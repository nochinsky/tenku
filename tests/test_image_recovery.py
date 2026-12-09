"""A rejected image in a successful HTTP stream must not poison the rest of the run."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakes import call, chat_message, load_runtime, make_session, meta, say, send_sse, stream_chunks, transcript


NORMALIZATION_ERROR = (
    "input_image image_url normalization error: expected normalized InputImageContentCore.image_url "
    "to contain an inline base64 image data URL; violation: must be a base64 data URL"
)


def append_image(url):
    return "\n".join([
        "python3 - <<'PY'",
        "import json, os",
        "from pathlib import Path",
        "p = Path(os.environ['TENKU_SESSION']) / 'transcript.json'",
        "t = json.loads(p.read_text())",
        "t['items'].append({'role': 'user', 'content': [",
        "    {'type': 'text', 'text': 'Keep the completed investigation.'},",
        "    {'type': 'image_url', 'image_url': {'url': " + repr(url) + "}}]})",
        "p.write_text(json.dumps(t))",
        "PY",
    ])


def images(items):
    return [p["image_url"]["url"] for i in items if isinstance(i.get("content"), list)
            for p in i["content"] if p.get("type") == "image_url"]


def texts(items):
    return [p.get("text", "") for i in items if isinstance(i.get("content"), list) for p in i["content"]]


@pytest.mark.parametrize("edited", [True, False], ids=["edited-transcript", "resumed-transcript"])
def test_streamed_image_rejection_allows_the_agent_to_fix_the_input(tmp_path, edited):
    requests = []
    bad_url = "file:///tmp/diagnostic-image.png"
    good_url = "data:image/png;base64,iVBORw0KGgo="

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            parts = images(body["messages"])
            if bad_url in parts:
                send_sse(self, [{"error": {"code": "unknown_error", "message": NORMALIZATION_ERROR}}])
                return
            if parts:
                output = [say("recovered")]
            elif len(requests) == 1:
                output = [call("bash", 1, command=append_image(bad_url))]
            else:
                output = [call("bash", 2, command=append_image(good_url))]
            send_sse(self, [*stream_chunks(chat_message(output), {"prompt_tokens": 10, "completion_tokens": 1}),
                            "[DONE]"])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        h = make_session(tmp_path, f"http://127.0.0.1:{server.server_address[1]}", max_turns=8)
        mod = load_runtime(h)
        agent = mod.Agent(h)
        agent.start()
        if not edited:
            agent.items.append(agent.provider.user([
                {"type": "input_text", "text": "Keep the completed investigation."},
                {"type": "input_image", "image_url": bad_url},
            ]))
            agent.save_transcript()
            agent.save_meta()
        events, waits = [], []
        agent.observer = lambda kind, data: events.append((kind, data))
        agent._sleep = waits.append
        assert agent.run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert len(requests) == (4 if edited else 3)
    rejected = next(i for i, body in enumerate(requests) if bad_url in images(body["messages"]))
    recovered = requests[rejected + 1]["messages"]
    assert not images(recovered)
    assert any("removed because the API rejected it as invalid image data" in t for t in texts(recovered))
    assert "Keep the completed investigation." in texts(recovered)
    assert not waits and not [data for kind, data in events if kind == "retry"]
    assert good_url in images(transcript(h))
    assert meta(h)["status"] == "done" and meta(h)["finish_summary"] == "recovered"
    assert meta(h)["bash_calls"] == (2 if edited else 1)
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert len([item for item in journal if item["kind"] == "image_strip"]) == 1


def test_image_recovery_stops_if_there_are_no_image_parts_to_remove(tmp_path, monkeypatch):
    h = make_session(tmp_path, "https://example.invalid/v1")
    mod = load_runtime(h)
    agent = mod.Agent(h)
    attempts, waits = [], []

    def fail(provider, agent, token):
        attempts.append(list(agent.items))
        raise mod.StreamFailure("unknown_error", json.dumps({"error": {"message": NORMALIZATION_ERROR}}))

    monkeypatch.setattr(mod._providers.Chat, "send", fail)
    agent._sleep = waits.append
    assert agent.run() == 1
    assert len(attempts) == 1 and not waits
    assert meta(h)["status"] == "error"
    assert transcript(h)[0]["content"] == (h / "task.md").read_text()
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert not [item for item in journal if item["kind"] == "image_strip"]
