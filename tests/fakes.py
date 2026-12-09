"""Test helpers: a scripted model server (Chat Completions) and a session directory for headless runs."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "src" / "tenku"
RUNTIME = PKG / "runtime"
PROMPT = PKG / "prompt.md"


def load_runtime(session: Path):
    os.environ["TENKU_SESSION"] = str(session)
    importlib.import_module("tenku.runtime")      # the parent package of the fresh copy below
    name = "tenku.runtime._agent_under_test"      # a fresh agent module per test; its siblings are shared
    spec = importlib.util.spec_from_file_location(name, RUNTIME / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def send_json(handler, status, payload, headers=None):
    data = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    for k, v in (headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(data)


def chat_message(output):
    """The assistant message a Chat Completions server returns for a script entry: say() and call() items (or
    messages already in Chat form, passed as they are)."""
    content, calls = "", []
    for item in output:
        if item.get("type") == "message":
            content += "".join(p.get("text", "") for p in item.get("content") or [])
        elif item.get("type") == "function_call":
            calls.append({"id": item["call_id"], "type": "function",
                          "function": {"name": item["name"], "arguments": item.get("arguments") or "{}"}})
        elif item.get("role") == "assistant":
            content += item.get("content") or ""
            calls += item.get("tool_calls") or []
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = calls
    return msg


def stream_chunks(msg, usage, model="fake"):
    """The chunks a streamed Chat Completions call produces for *msg*: the content, each tool call in two pieces
    (as servers split them), the finish reason, then usage in a chunk of its own."""
    if msg.get("content"):
        yield {"choices": [{"index": 0, "delta": {"role": "assistant", "content": msg["content"]}}]}
    for n, c in enumerate(msg.get("tool_calls") or []):
        raw = c["function"]["arguments"]
        yield {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": n, "id": c["id"], "type": "function", "function": {"name": c["function"]["name"],
                                                                           "arguments": raw[:5]}}]}}]}
        yield {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": n, "function": {"arguments": raw[5:]}}]}}]}
    yield {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}]}
    yield {"choices": [], "usage": usage, "model": model}


def send_sse(handler, chunks, content_type="text/event-stream"):
    handler.send_response(200)
    if content_type:
        handler.send_header("Content-Type", content_type)
    handler.end_headers()
    for chunk in chunks:
        handler.wfile.write(f"data: {chunk if isinstance(chunk, str) else json.dumps(chunk)}\n\n".encode())
    handler.wfile.flush()


def usage(k):
    return {"prompt_tokens": 1000 + k, "prompt_tokens_details": {"cached_tokens": 900},
            "completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 20}}


class FakeModel:
    """A scripted model server (Chat Completions): each entry is a list of say()/call() items (or a callable taking
    the request body and returning one) for one request. Streams server-sent events when the request asks for it,
    otherwise returns one JSON response. `url` is its API base, /v1 included."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.headers: list[dict] = []
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.rstrip("/").endswith("/models"):
                    send_json(self, 200, {"object": "list", "data": [{"id": "fake", "object": "model"}]})
                else:
                    send_json(self, 404, {"error": {"message": "not found"}})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                srv.requests.append(body)
                srv.paths.append(self.path)
                srv.headers.append(dict(self.headers))
                k = len(srv.requests) - 1
                if k >= len(srv.script):
                    output = [say("script exhausted")]
                else:
                    output = srv.script[k](body) if callable(srv.script[k]) else srv.script[k]
                msg = chat_message(output)
                if body.get("stream"):
                    send_sse(self, [*stream_chunks(msg, usage(k)), "[DONE]"])
                else:
                    finish = "tool_calls" if msg.get("tool_calls") else "stop"
                    send_json(self, 200, {"id": f"chat{k}", "model": "fake", "usage": usage(k), "choices": [
                        {"index": 0, "message": msg, "finish_reason": finish}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Stalls:
    """A model server that streams the start of a reply and then waits; the next request is answered at once."""

    def __init__(self):
        self.requests, self.stop = [], threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                outer.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if len(outer.requests) > 1:
                    send_sse(self, [*stream_chunks({"role": "assistant", "content": "go on"}, usage(1)), "[DONE]"])
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ("Half of a ", "reply"):
                    chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                outer.stop.wait(20)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.stop.set()
        self.httpd.shutdown()
        self.httpd.server_close()


def call(name, k, **args):
    return {"type": "function_call", "id": f"fc_{name}_{k}", "call_id": f"call_{name}_{k}", "name": name,
            "arguments": json.dumps(args)}


def say(text):
    return {"type": "message", "id": "msg1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def make_session(tmp_path: Path, url: str, **config) -> Path:
    """A headless session dir: prompt.md, task.md, config.json."""
    h = tmp_path / "session"
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    h.mkdir(parents=True)
    shutil.copyfile(PROMPT, h / "prompt.md")
    (h / "task.md").write_text("Create hello.txt containing hello.\n")
    cfg = {"api_base": url, "model": "fake", "workdir": str(work), "bash_timeout_s": 20, "api_key_env": None}
    cfg.update(config)
    (h / "config.json").write_text(json.dumps(cfg))
    return h


RUN = "import sys; from pathlib import Path; from tenku.runtime.agent import Agent; sys.exit(Agent(Path(sys.argv[1])).run())"


def run_runner(h: Path, timeout=120) -> subprocess.CompletedProcess:
    """A headless run of the session in a process of its own."""
    return subprocess.run([sys.executable, "-c", RUN, str(h)], cwd=h, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "TENKU_SESSION": str(h), "PYTHONPATH": str(PKG.parent)})


CHAT_IMAGE_PART = 'an image_url part ({"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}})'


def expected_prompt(h: Path, image_part: str = CHAT_IMAGE_PART) -> str:
    return PROMPT.read_text().replace("{transcript_path}", str(h / "transcript.json")).replace("{image_part}", image_part)


def transcript(h: Path):
    return json.loads((h / "transcript.json").read_text())["items"]


def meta(h: Path):
    return json.loads((h / ".state" / "meta.json").read_text())


def harness_notes(items):
    """The harness notes in a transcript (user messages that start with [harness])."""
    return [i["content"] for i in items if i.get("role") == "user" and isinstance(i.get("content"), str)
            and i["content"].startswith("[harness]")]


def sent_items(body):
    """The transcript a request carried: its messages without the system prompt."""
    return body["messages"][1:]


def text_of(msg):
    """A Chat message's text: its content string, or the text parts of a content list."""
    content = msg.get("content")
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def tool_outputs(items):
    """The tool results in a transcript, in order."""
    return [i["content"] for i in items if i.get("role") == "tool"]


def first_text(body):
    """The text of the first message after the system prompt: the task, with its context block."""
    return text_of(body["messages"][1])


def user_texts(items):
    """What the person said in a transcript: its user messages that are not harness notes."""
    return [text_of(i) for i in items if i.get("role") == "user" and not text_of(i).startswith("[harness]")]
