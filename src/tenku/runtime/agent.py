"""Tenku runtime: one ReAct loop; the model decides everything else, including what stays in its context.

A run lives in a session directory, $TENKU_SESSION (default /tenku). Only transcript edits are adopted at run
time:

  prompt.md         system prompt; loaded once at startup
  config.json       runtime settings; loaded once at startup (each key documented in the file)
  task.md           the task statement (first user message)
  transcript.json   the input items sent to the model, rewritten after every turn; an edited file replaces the in-memory
                    transcript before the next call (reverted, with the error shown, if the API rejects it)
  log/              journal.jsonl (every call/tool/note), harness.log, outputs/ (full tool outputs), result.md

The call trace (every request as sent, every outcome, every context edit: calltrace.py) is kept outside this tree, in
calltrace.trace_dir(root), where the model does not look for the context it removed.
  .state/           meta.json (counters, hashes), transcript.last_good.json, last_error.txt
"""
from __future__ import annotations

import base64
import contextlib
import errno
import getpass
import hashlib
import json
import os
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from . import auth as _auth
from . import calltrace as _trace
from . import providers as _providers
from . import shellenv as _shellenv
# Re-exported: the stream helpers live with the provider.
StreamFailure, StreamInterrupted = _providers.StreamFailure, _providers.StreamInterrupted
iter_sse = _providers.iter_sse

VERSION = "0.7.0"
H = Path(os.environ.get("TENKU_SESSION", "/tenku"))
RUNTIME_DIR = Path(__file__).resolve().parent
RETRY_DELAY_S = 0.2
CONNECTION_RETRY_DELAY_S = 5.0
NETWORK_ERRORS = (TimeoutError, ConnectionError, OSError)      # providers raise these (net.translate)
# Error codes that retrying cannot fix (OpenAI-compatible servers and the gateways in front of them use these).
NON_RETRYABLE_CODES = {
    "insufficient_quota", "quota_exceeded", "invalid_api_key", "authentication_error", "permission_error",
    "invalid_request_error", "context_length_exceeded", "model_not_found", "content_policy_violation",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "model": None,
    "api_base": None,
    "provider": "openai-chat",
    "api_key_env": "TENKU_API_KEY",
    "stream": True,
    "reasoning_effort": None,
    "max_output_tokens": None,
    "keep_reasoning_items": True,
    "workdir": "/app",
    "bash_timeout_s": 120,
    "tool_output_max_chars": 40000,
    "image_max_bytes": 4000000,
    "status_line": True,
    "max_turns": 1000,
    "context_window": None,
    "context_management": "auto",
    "reasoning_levels": None,
    "server_progress": None,
    "shell_environment_policy": None,
    "send_reasoning": "auto",
    "request_extra": None,
    "retry_budget_s": None,
    "request_max_retries": 4,
    "stream_max_retries": 5,
    "unbounded_connection_retries": True,
    "stream_idle_timeout_ms": 300000,
    "_doc": {
        "model": "model name sent to the server, which picks it by this name; null = none sent, the server's own",
        "api_base": "the model server's OpenAI-compatible base URL including /v1 (`tenku connect` sets it); "
                    "POST {api_base}/chat/completions",
        "provider": "openai-chat: the API (Chat Completions, the only one), and the format of transcript.json",
        "api_key_env": "environment variable holding the server's API key (else the key `tenku connect` saved under "
                       "that name); none = no Authorization header",
        "stream": "stream responses as server-sent events",
        "reasoning_effort": "low | medium | high | ...: reasoning effort of every model call; null = none sent, the "
                            "server decides",
        "max_output_tokens": "cap on output tokens per model call; null = no cap",
        "keep_reasoning_items": "keep the model's reasoning in the transcript (reasoning_content)",
        "workdir": "cwd of bash and the base for relative paths",
        "bash_timeout_s": "default seconds before a bash command is killed (bash may pass timeout_s per call)",
        "tool_output_max_chars": "a tool result longer than this is truncated in the middle in the transcript; "
                                 "the full text is saved under log/outputs/",
        "image_max_bytes": "largest image file attached from the person's message (pasted, dropped or named)",
        "status_line": "append a one-line status (turn, context size, tokens, elapsed) after every turn",
        "max_turns": "the loop stops after this many turns",
        "context_window": "the model's context window in tokens, shown to you in the status line; null = not shown",
        "context_management": "auto | off: at 80% of context_window the framework cuts the output of all but the "
                              "last 10 commands (each kept in a file), then reasoning from before the person's "
                              "latest message; it never summarizes",
        "server_progress": "ask the server for its progress reading a long prompt (llama.cpp's "
                           "return_progress), shown while it reads and keeping the connection alive; set for llama.cpp",
        "reasoning_levels": "the efforts the model's server lists (llama.cpp's /props); only these are "
                            "sent as reasoning_effort, for any model. null = not listed: decided by the model's name",
        "shell_environment_policy": "Subprocess env filter: inherit (all|core|none), "
                                    "ignore_default_excludes, exclude, include_only, set",
        "send_reasoning": "auto | true | false: send earlier reasoning back where the model expects it",
        "request_extra": "extra request fields for the server, e.g. {\"temperature\": 0.6, \"top_k\": 20}",
        "retry_budget_s": "optional cap on accumulated retry waits per model call, excluding request time; "
                          "null = use retry counts and keep waiting for a lost network",
        "request_max_retries": "HTTP request retries (0-100, default 4)",
        "stream_max_retries": "stream reconnection retries (0-100, default 5)",
        "unbounded_connection_retries": "keep waiting for failed remote connections until cancelled",
        "stream_idle_timeout_ms": "milliseconds without response data before reconnecting (default 300000)",
    },
}

def tool_specs(user: str = "root") -> list[dict[str, Any]]:
    """The one tool, bash. Its description names the account commands run as (root in most task containers)."""
    return [
    {
        "type": "function",
        "name": "bash",
        "description": (
            f"Run a bash command (bash -lc) as {user}. Every call is a new shell that starts in the working folder "
            "(cwd in <environment>), so cd and variables do not carry over between calls. Returns combined "
            "stdout+stderr and the exit code; the process group is killed after timeout_s seconds (default from "
            "config.json). For a job that "
            "should keep running, start it detached and log to a file: nohup CMD > LOG 2>&1 &  then read LOG later."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_s": {"type": "integer", "description": "seconds before the command is killed"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    ]


TOOLS: list[dict[str, Any]] = tool_specs("root")


# ----------------------------------------------------------------------------------------------------------------- #
def now() -> float:
    return time.time()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, data: Any) -> bytes:
    raw = (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return raw


def src_hash(src: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(src.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(src)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def image_mime(data: bytes) -> str:
    """Supported image MIME sniffed from the leading bytes, or "" when the payload is not one.

    The extension is not evidence: a .png that is an HTML error page, a truncated download or a placeholder will be
    rejected by the API for the whole request, and because the part stays in the transcript every later turn (and every
    crash resume) fails the same way. Sniffing keeps a bad file a tool error the model can see and work around."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def valid_text(text: str) -> str:
    """*text* without lone surrogates (what Python makes of a file name or path that is not UTF-8), as "?": the APIs
    refuse a request that has one, and the files Tenku writes cannot hold them."""
    return text.encode("utf-8", errors="replace").decode("utf-8")


def image_part(data: bytes) -> dict[str, Any] | None:
    """An input_image part for *data*, or None when it is not a png/jpeg/gif/webp image."""
    mime = image_mime(data)
    if not mime:
        return None
    return {"type": "input_image", "image_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
            "detail": "auto"}


REQUIRED_ARGS = {"bash": ("command",)}
# The statuses with which an API refuses a request it cannot use, once retries are spent: after an edit of the
# transcript that the API has not accepted yet, the edit is taken back.
EDIT_REJECTED = (400, 422, 500)
# A server refusing the conversation over a tool call's arguments that are not a JSON object (llama.cpp's own words,
# and its chat templates').
BAD_ARGUMENTS = re.compile(r"Failed to parse tool call arguments|Unexpected argument types", re.I)
# A 500 that is a local server saying it could not read the request (llama.cpp, its chat templates): the same request
# fails the same way, so it goes straight to the recoveries instead of being tried again.
UNREADABLE_REQUEST = re.compile(BAD_ARGUMENTS.pattern + r"|Invalid base64 value|raise_exception|While executing \w+ "
                                r"at line \d+", re.I)
# A request larger than the model's window, as the APIs and local servers say it.
CONTEXT_FULL = re.compile(r"context (length|window)|maximum context|prompt is too long|input token count.*exceeds|"
                          r"exceeds the available context size|exceed_context_size_error", re.I)
NO_RESULT = "[harness] this tool call has no result: the agent process stopped before it returned"
# The APIs' answers to a tool call without a result (Messages, Responses, Chat Completions).
UNPAIRED = re.compile(r"`tool_use` ids were found without `tool_result` blocks|No tool output found for function call|"
                      r"must be followed by tool messages responding to each|number of function response parts|"
                      r"not the same number of function calls and responses", re.I)


def invalid_arguments(name: str | None, args: Any) -> str | None:
    """Why a tool call cannot run as given, or None. Streamed tool inputs can arrive truncated or mistyped."""
    if not isinstance(args, dict):
        return f"{name}: arguments must be a JSON object; nothing was run. Received: {json.dumps(args)[:500]}"
    missing = [k for k in REQUIRED_ARGS.get(str(name), ()) if not isinstance(args.get(k), str)]
    if missing:
        return f"{name}: missing or invalid argument(s) {', '.join(missing)}; nothing was run. Received: {json.dumps(args)[:500]}"
    t = args.get("timeout_s") if name == "bash" else None
    if t is not None and not (isinstance(t, (int, float)) or (isinstance(t, str) and t.strip().isdigit())):
        return "bash: timeout_s must be a number of seconds; nothing was run"
    return None


IMAGE_TOKENS_EST = 1500                # a rough per-image figure for the display's estimate (not billed, not sent)
# What a cut tool result becomes (/trim, and the harness near the context limit), and the length below which a
# result is left alone (the stub would not be much shorter than it)
TRIMMED = "[cut by the user to free context; full output: {path}]"
CUT_AUTO = "[cut by the framework to free context; full output: {path}]"
CUT_PREFIX = "[cut by the "
TRIM_MIN_CHARS = 400
# context_management "auto": from AUTO_AT of the window, the output of all but the last AUTO_KEEP commands is cut, then,
# if still needed, reasoning from before the person's latest message. Masking old output and keeping the last 10
# matched or beat LLM summaries at half the cost (arXiv 2508.21433); models of this size do not manage their own
# context (arXiv 2610.34425). It runs in one go, rarely, because a local server reads the prompt again after each cut.
AUTO_AT = 0.8
AUTO_KEEP = 10
AUTO_MIN_GAIN = 0.05


def text_of_user(item: dict[str, Any]) -> str:
    """The text of a user message: a string, or the text parts of a list."""
    content = item.get("content")
    if isinstance(content, str):
        return content
    return " ".join(str(p.get("text", "")) for p in content or [] if isinstance(p, dict))


def text_size(value: Any) -> tuple[int, int]:
    """(JSON characters without image data, number of images) of transcript items. An image is hundreds of KB of
    base64 but only a thousand or two tokens, so a context estimate scaled by bytes must leave images out."""
    images = 0

    def strip(v: Any) -> Any:
        nonlocal images
        if isinstance(v, dict):
            if v.get("type") in ("input_image", "image", "image_url"):
                images += 1
                return {"type": v.get("type")}
            return {k: strip(x) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v

    return len(json.dumps(strip(value), ensure_ascii=False)), images


def estimate_tokens(t0: int, before: list[Any], after: list[Any]) -> tuple[int | None, int, int]:
    """The context after an edit, from the context before it (*t0* tokens): text scaled by its size, images counted.
    Returns (estimate, images before, images after)."""
    (b, bi), (a, ai) = text_size(before), text_size(after)
    if not t0 or not b:
        return None, bi, ai
    text = max(t0 - bi * IMAGE_TOKENS_EST, 0)
    return round(text * a / b + ai * IMAGE_TOKENS_EST), bi, ai


IMAGE_TYPES = ("input_image", "image", "image_url")     # Responses, Messages, Chat Completions
TEXT_TYPES = (None, "text", "input_text", "output_text")
VIEW_LABEL_CHARS = 400                 # text a model may add beside the images it views ("[screenshot of ...]")


def image_payload(part: dict[str, Any]) -> str:
    """An image part's data (a data: URL, base64, or a URL), whichever of the three formats it is in."""
    if part.get("type") == "image":
        src = part.get("source") or {}
        return str(src.get("data") or src.get("url") or "")
    url = part.get("image_url")
    return str((url.get("url") if isinstance(url, dict) else url) or "")


def image_size(payload: str) -> dict[str, Any]:
    """{"kb": size, "w": width, "h": height} of a base64 image (width and height when the header gives them);
    {"kb": 0, "link": payload} for a URL or a file's path, which is not image data. (Base64 can start with "/".)"""
    if not payload.startswith("data:") and ("://" in payload[:16] or (
            len(payload) < 1024 and re.search(r"\.(png|jpe?g|gif|webp)$", payload, re.I))):
        return {"kb": 0, "link": payload[:200]}
    b64 = payload.split("base64,", 1)[1] if payload.startswith("data:") else payload
    out = {"kb": len(b64) * 3 // 4 // 1024}
    try:
        head = base64.b64decode(b64[:87_384] + "=" * (-len(b64[:87_384]) % 4))
    except ValueError:
        return out
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
        out["w"], out["h"] = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        out["w"], out["h"] = int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
    elif head[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(head) and head[i] == 0xFF:
            marker, length = head[i + 1], int.from_bytes(head[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                out["h"], out["w"] = int.from_bytes(head[i + 5:i + 7], "big"), int.from_bytes(head[i + 7:i + 9], "big")
                break
            i += 2 + length
    return out


def _edit_tokens(value: Any, out: list[tuple[str, str]]) -> None:
    """A transcript flattened for comparing two versions of it: ("t", text), ("i", image data), ("u", a user
    message's own fields) and ("o", anything else's own fields). A string content and a list of one text block are
    the same text, so turning one into the other is not a change."""
    if isinstance(value, str):
        out.append(("t", value))
    elif isinstance(value, list):
        for v in value:
            _edit_tokens(v, out)
    elif isinstance(value, dict):
        if value.get("type") in IMAGE_TYPES:
            out.append(("i", image_payload(value)))
        elif value.get("type") in TEXT_TYPES and isinstance(value.get("text"), str) and "content" not in value:
            out.append(("t", value["text"]))
        else:
            own = {k: v for k, v in value.items() if k != "content"}
            out.append(("u" if own.get("role") == "user" and own.get("type") in (None, "message") else "o",
                        json.dumps(own, sort_keys=True, ensure_ascii=False)))
            _edit_tokens(value.get("content"), out)
    elif value is not None:
        out.append(("o", json.dumps(value)))


def viewed_images(before: list[Any], after: list[Any]) -> list[dict[str, Any]] | None:
    """When an edit only puts images into the transcript, the way the prompt tells the model to view one, the new
    images' sizes; None when it changed anything else. Short labels beside the images, a user message holding them,
    and images taken out at the same time (swapping a screenshot for a newer one) still count as viewing."""
    a: list[tuple[str, str]] = []
    b: list[tuple[str, str]] = []
    _edit_tokens(before, a)
    _edit_tokens(after, b)
    had = {d for k, d in a if k == "i"}
    added = [d for k, d in b if k == "i" and d not in had]
    if not added:
        return None
    a, b = [t for t in a if t[0] != "i"], [t for t in b if t[0] != "i"]
    i, label = 0, 0
    for t in b:
        if i < len(a) and t == a[i]:
            i += 1
        elif t[0] == "t":
            label += len(t[1])
        elif t[0] != "u":
            return None
    if i < len(a) or label > VIEW_LABEL_CHARS:
        return None
    return [image_size(d) for d in added]


def truncate_middle(text: str, limit: int, full_path: str | None) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    removed = len(text) - head - tail
    where = f"; full output: {full_path}" if full_path else ""
    return text[:head] + f"\n…[{removed} chars truncated{where}]…\n" + text[-tail:]


class ModelError(Exception):
    """An API call that failed for good. *status* 0: no answer at all (the connection, not the service)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:2000]}" if status else body[:2000])
        self.status = status
        self.body = body
        self.code = _auth.error_code(body)
        self.retried_s = 0.0


def image_input_error(body: str) -> bool:
    """Some gateways report image validation as an HTTP 200 stream with an unknown error code."""
    return bool(re.search(r"input_image image_url normalization error|\binvalid_image(?:_[a-z]+)?\b|"
                          r"\binvalid image\b|\bimage data\b.*\b(?:invalid|valid image|decode)\b", body, re.I))


def _connection_problem(exc: BaseException | None) -> str:
    """What went wrong with a connection, in words rather than an exception's repr."""
    if isinstance(exc, StreamInterrupted):
        return "the connection was cut before the reply was finished"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "the service did not answer in time"
    if isinstance(exc, ConnectionRefusedError):
        return "the connection was refused (is the service running at that address?)"
    if isinstance(exc, socket.gaierror):
        return "the service's address could not be found (DNS); check the network or api_base"
    if isinstance(exc, ssl.SSLError):
        return f"could not reach the service: {exc}"
    if isinstance(exc, ConnectionError):
        return f"the connection failed ({type(exc).__name__}: {exc})" if str(exc) else "the connection failed"
    return str(exc) if exc else "no answer"


LOCAL_REFUSED_TRIES = 3          # attempts at an address on this machine that refuses, before the turn says so


def refused_here(exc: BaseException, api_base: Any) -> bool:
    """A connection refused by an address on this machine (localhost, 127.x, ::1): nothing listens there."""
    from urllib.parse import urlparse
    refused = isinstance(exc, ConnectionRefusedError) or "connection refused" in str(exc).lower() \
        or "errno 61" in str(exc).lower() or "errno 111" in str(exc).lower()
    host = (urlparse(str(api_base or "")).hostname or "").lower()
    return refused and (host in ("localhost", "::1", "0.0.0.0") or host.startswith("127."))


def error_detail(body: str) -> str:
    """The message inside a server's error body: {"error": {"message"}} (OpenAI-compatible servers, most gateways), a
    list of those, {"message"} or {"detail"}; an HTML page by its title; anything else as it came, cut short."""
    text = (body or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        inner = data.get("error", data)
        if isinstance(inner, str):
            return _innermost(inner)
        if isinstance(inner, dict):
            for key in ("message", "detail", "error_description"):
                if isinstance(inner.get(key), str) and inner[key].strip():
                    return _innermost(inner[key])
        if isinstance(data.get("detail"), str):
            return _innermost(data["detail"])
    title = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
    if title:
        return title.group(1).strip()[:200]
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    return text[:400] or "no details"


def _innermost(message: str) -> str:
    """A gateway (LiteLLM, say) puts the service's whole error body inside its own message: "litellm.APIError: …
    {"error": {"message": "You have exceeded your monthly quota"}} … model group failed". The service's message is
    the one that says what is wrong."""
    start = message.find("{")
    if start >= 0:
        try:
            inner, _ = json.JSONDecoder().raw_decode(message[start:])
        except ValueError:
            inner = None
        if isinstance(inner, (dict, list)):
            deeper = error_detail(json.dumps(inner))
            if deeper != "no details" and not deeper.startswith("{"):
                return deeper
    return re.sub(r"\s+", " ", message).strip()[:400]


def retry_delay(attempt: int) -> float:
    return RETRY_DELAY_S * 2 ** min(attempt, 32) * random.uniform(0.9, 1.1)


def connection_failure(exc: BaseException) -> bool:
    return isinstance(exc, (ConnectionError, socket.gaierror)) or getattr(exc, "errno", None) in (
        errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH)


def network_error(exc: BaseException) -> bool:
    return connection_failure(exc) or isinstance(exc, (TimeoutError, ssl.SSLError))


class Cancelled(Exception):
    """The person stopped the turn (Agent.cancel from another thread)."""


class SessionBusy(RuntimeError):
    """Another Tenku process is currently running a turn in this session directory."""


# ----------------------------------------------------------------------------------------------------------------- #
class Agent:
    def __init__(self, root: Path = H) -> None:
        self.h = root
        self.log_dir = root / "log"
        self.state_dir = root / ".state"
        self.out_dir = self.log_dir / "outputs"
        for d in (self.log_dir, self.state_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.cfg: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.prompt: str = ""
        self.items: list[dict[str, Any]] = []
        self.transcript_sha: str = ""
        self.saved_len: int = 0             # number of items in the transcript.json we last wrote
        self.saved_bytes: int = 0           # its size
        self.edited_pending: bool = False   # an edited transcript has not yet been accepted by the API
        self.context_est: int | None = None # the estimated context after an edit, until a request reports usage
        self.notes: list[str] = []          # harness notes queued for the next turn
        self.meta: dict[str, Any] = {
            "turn": 0, "t0": now(), "status": "running", "finish_summary": None, "model_calls": 0,
            "input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
            "last_context_tokens": 0, "model_latency_s": 0.0, "throttle_waits": 0, "throttle_wait_s": 0.0,
            "tool_calls": 0, "bash_calls": 0, "patches": 0, "images": 0,
            "restarts": 0, "crashes": 0, "transcript_edits": 0, "config_reloads": 0, "prompt_reloads": 0,
            "src_hash": "", "transcript_sha": "", "version": VERSION,
            "session_id": uuid.uuid4().hex,
        }
        self.stream_listener: Callable[[str, dict[str, Any]], Any] | None = None   # sees every streamed event
        self._pending_summaries: list[str] = []
        self._cancel = threading.Event()     # set by cancel() from another thread; checked at every step
        self._cancel_lock = threading.Lock() # synchronizes cancel() with _proc / _abort registration
        self._proc: subprocess.Popen | None = None    # the running bash command, so cancel() can kill it
        self._resp: Any = None                         # the open model response, so cancel() can cut it
        self._abort: Callable[[], None] | None = None  # cuts the active network socket even before headers arrive
        self.tools_gate: Any = None                    # an Event set once the files' snapshot is taken (see ui)
        self._inbox: list[tuple[str, list[dict[str, Any]]]] = []  # keep each message paired with its images
        self._inbox_lock = threading.Lock()
        self.trace = _trace.Trace(_trace.trace_dir(root))   # what each call sent and got back; out of the model's view
        self._req: int | None = None                    # the request being sent in this attempt (trace number)
        self._summary = ""                              # the reasoning summary part being streamed
        self.observer: Callable[[str, dict[str, Any]], Any] | None = None   # a display: model calls, tools, edits, logs
        self.pre_bash_hook: Callable[[str], str | None] | None = None
        self.post_bash_hook: Callable[[str, int, float], Any] | None = None
        self.log_to_stderr = True
        self.connect_hint = "`tenku connect`"      # how the person sets up the server where they are (ui: /connect)
        try:
            self.user = getpass.getuser()
        except Exception:  # noqa: BLE001
            self.user = "the current user"
        self.provider: Any = _providers.get(None)

    @property
    def tools(self) -> list[dict[str, Any]]:
        return tool_specs(self.user)

    # ---- files -------------------------------------------------------------------------------------------------- #
    def log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        with open(self.log_dir / "harness.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if self.log_to_stderr:
            print(line, file=sys.stderr, flush=True)
        self.observe("log", message=msg)

    def observe(self, kind: str, **data: Any) -> None:
        if self.observer:
            try:
                self.observer(kind, data)
            except Exception:  # noqa: BLE001  (a display problem must never stop the agent)
                pass

    # ---- control from another thread (interactive UI) ------------------------------------------------------------ #
    def reset_cancel(self) -> None:
        with self._cancel_lock:
            self._cancel.clear()

    def _set_abort(self, fn: Callable[[], None] | None) -> None:
        with self._cancel_lock:
            self._abort = fn
            cancelled = self._cancel.is_set()
        if fn is not None and cancelled:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def cancel(self) -> None:
        """Stop the running turn: cut the model response, kill the running command; submit() raises Cancelled."""
        with self._cancel_lock:
            self._cancel.set()
            proc, resp, abort = self._proc, self._resp, self._abort
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if abort is not None:
            try:
                abort()
            except Exception:  # noqa: BLE001
                pass
        elif resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _sleep(self, seconds: float) -> None:
        if self._cancel.wait(seconds):
            raise Cancelled()

    def queue_message(self, text: str, images: list[dict[str, Any]] | None = None) -> None:
        """Keep a whole message for the model's next call."""
        with self._inbox_lock:
            self._inbox.append((text, list(images or [])))

    def unqueue(self, text: str) -> bool:
        """Take back the latest matching message before the model's next call reads it."""
        with self._inbox_lock:
            for i in range(len(self._inbox) - 1, -1, -1):
                if self._inbox[i][0] == text:
                    del self._inbox[i]
                    return True
            return False

    def take_pending(self, limit: int | None = None) -> list[tuple[str, list[dict[str, Any]]]]:
        """Take queued messages with their image parts, in delivery order."""
        with self._inbox_lock:
            taken = self._inbox[:limit]
            del self._inbox[:limit]
            return taken

    def take_inbox(self) -> list[str]:
        """The terminal interface's text-only inbox."""
        return [text for text, _ in self.take_pending()]

    def _on_stream(self, kind: str, data: dict[str, Any]) -> None:
        self._check_cancel()
        if kind == "response.reasoning_summary_text.delta":
            self._summary += str(data.get("delta") or "")
        elif kind == "response.reasoning_summary_part.done" and self._summary:
            self.trace.note(self._req, "summary", text=self._summary)
            # A failed attempt's thoughts must not reappear after reloading the conversation.
            self._pending_summaries.append(self._summary[:20000])
            self._summary = ""
        if self.stream_listener:
            self.stream_listener(kind, data)
        self.observe("stream", event=kind, data=data)

    def journal(self, kind: str, **fields: Any) -> None:
        rec = {"ts": round(now(), 3), "turn": self.meta["turn"], "kind": kind, **fields}
        with open(self.log_dir / "journal.jsonl", "a", encoding="utf-8", errors="replace") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def load_config(self) -> None:
        p = self.h / "config.json"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raw = write_json(p, DEFAULT_CONFIG)
        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("config.json must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"[harness] config.json is not valid JSON ({exc}); the previous settings stay in effect.")
            return
        cfg = dict(DEFAULT_CONFIG)
        cfg.update(data)
        self.cfg = cfg

    def load_prompt(self) -> None:
        p = self.h / "prompt.md"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raw = b"You are a coding agent.\n"
            p.write_bytes(raw)
        # The prompt names the transcript by its real path, wherever this session lives, and an image in the words of
        # the API whose format transcript.json is in.
        self.prompt = (raw.decode("utf-8").replace("{transcript_path}", str(self.h / "transcript.json"))
                       .replace("{image_part}", self.provider.image_part))

    def append_note(self, text: str) -> None:
        """A harness note to the model: user text (Chat Completions has no mid-conversation system message that
        every chat template accepts)."""
        self.provider.add_note(self, text)

    def flush_notes(self) -> None:
        if self.notes:
            self.append_note("\n".join(self.notes))
            self.notes = []

    def repair_tool_pairs(self) -> int:
        """Give tool calls left without a result (a crash mid-turn) an error result, so the next request is valid."""
        added = self.provider.pair_calls(self.items, NO_RESULT)
        if added:
            self.notes.append(f"[harness] {added} tool call(s) had no result because the agent process stopped "
                              "before they returned; each got an error result. Re-run them if still needed.")
            self.journal("tool_result_repair", added=added)
            self.save_transcript()
            self.save_meta()
        return added

    # ---- content-filter refusals --------------------------------------------------------------------------------- #
    def handle_refusal(self, resp: dict[str, Any]) -> str | None:
        """A response that the server's content filter stopped (finish_reason content_filter) ends the turn: none of
        it is kept in the transcript or run, and the request is not retried. Returns what the person is told, or None
        when the response is not a refusal."""
        details = resp.get("refusal")
        if details is None:
            return None
        category = details.get("category") if isinstance(details, dict) else None
        self.journal("refusal", details=details, discarded_blocks=len(resp.get("output") or []))
        self.trace.note(self._req, "refusal", category=category, discarded_blocks=len(resp.get("output") or []))
        self.log(f"content filter refusal [{category or 'unknown'}] on {self.cfg['model']}: stopped")
        return ("the server's content filter declined this turn" + (f" ({category})" if category else "")
                + "; nothing from that response was kept or run")

    def save_transcript(self, good: bool = True) -> None:
        self.meta["transcript_edit_pending"] = self.edited_pending
        raw = write_json(self.h / "transcript.json", {"items": self.items})
        self.saved_bytes = len(raw)
        self.transcript_sha = sha(raw)
        self.saved_len = len(self.items)
        self.meta["transcript_sha"] = self.transcript_sha
        # An edited transcript becomes "last good" only once the API has accepted it; a crashed turn never does.
        if good and not self.edited_pending:
            shutil.copyfile(self.h / "transcript.json", self.state_dir / "transcript.last_good.json")

    def trim_outputs(self) -> dict[str, Any] | None:
        """The person's /trim: tool results from before their last message become a stub naming a file that holds the
        result exactly as the model saw it, so nothing is lost to the model. Short results and ones already cut stay.
        Returns {"cut", "chars", "tokens_before", "tokens_after"} (the token figures estimated), or None when there
        is nothing to cut."""
        with self._session_lock():
            self.sync()                                   # another terminal's turns, and an edit not yet sent
            self.load_transcript_if_edited(when="between turns")
            return self._trim_outputs()

    def last_user_index(self) -> int | None:
        """The person's latest message (harness notes and the status line are user items too, and do not count)."""
        return max((i for i, it in enumerate(self.items) if it.get("role") == "user"
                    and not text_of_user(it).startswith("[harness]")), default=None)

    def _cuttable(self, upto: int, keep: int) -> list[int]:
        """Tool results before index *upto*, other than the last *keep* tool results, that are long enough to cut and
        not cut already."""
        tools = [i for i, it in enumerate(self.items) if it.get("role") == "tool"]
        kept = set(tools[-keep:]) if keep > 0 else set()
        return [i for i in tools if i < upto and i not in kept and isinstance(self.items[i].get("content"), str)
                and len(self.items[i]["content"]) > TRIM_MIN_CHARS
                and not self.items[i]["content"].startswith(CUT_PREFIX)]

    def _cut_results(self, upto: int, keep: int, stub: str) -> tuple[list[dict[str, Any]], list[int], int]:
        """Those tool results become *stub*, each kept whole in a file under log/outputs. Returns (new items, indexes
        cut, characters removed)."""
        items, cut, chars = [dict(it) for it in self.items], self._cuttable(upto, keep), 0
        for k, i in enumerate(cut, 1):
            content = items[i]["content"]
            path = self.out_dir / f"cut_t{self.meta['turn']:03d}_{k}.txt"
            n = 1
            while path.exists():                          # a second cut at the same turn
                n += 1
                path = self.out_dir / f"cut_t{self.meta['turn']:03d}_{k}_{n}.txt"
            path.write_text(content, encoding="utf-8", errors="replace")
            items[i]["content"] = stub.format(path=path)
            chars += len(content) - len(items[i]["content"])
        return items, cut, chars

    def manage_context(self) -> dict[str, Any] | None:
        """context_management "auto", before each model call: once the context reaches AUTO_AT of the window, cut
        the output of all but the last AUTO_KEEP commands; if the estimate is still over, drop the reasoning from
        before the person's latest message (earlier tasks). Never summarizes or rewrites. Nothing is done unless it
        frees AUTO_MIN_GAIN of the window, so cuts come in chunks rather than one output per turn, each of which
        would have the server read the prompt again. Returns what was done, or None; when nothing is worth cutting
        the request goes as it is, and a full window ends the turn as before."""
        window = int(self.cfg.get("context_window") or 0)
        t0 = self.context_est or int(self.meta.get("last_context_tokens") or 0)
        if self.cfg.get("context_management", "auto") != "auto" or not window or t0 < AUTO_AT * window:
            return None
        old, last = self.items, self.last_user_index()
        cut = self._cuttable(len(old), AUTO_KEEP)
        preview = [dict(it) for it in old]
        for i in cut:                                     # the stub's length, before any file is written
            preview[i]["content"] = CUT_AUTO.format(path=self.out_dir / "cut_t000_00.txt")
        t1 = estimate_tokens(t0, old, preview)[0] or t0
        thinking: list[int] = []
        if t1 >= AUTO_AT * window and last:
            thinking = [i for i in range(last) if old[i].get("role") == "assistant"
                        and (old[i].get("reasoning_content") or old[i].get("reasoning"))]
            for i in thinking:
                preview[i] = {k: v for k, v in preview[i].items() if k not in ("reasoning_content", "reasoning")}
            t1 = estimate_tokens(t0, old, preview)[0] or t1
        if t0 - t1 < AUTO_MIN_GAIN * window:
            return None
        items, cut, chars = self._cut_results(len(old), AUTO_KEEP, CUT_AUTO)
        for i in thinking:
            items[i] = {k: v for k, v in items[i].items() if k not in ("reasoning_content", "reasoning")}
        t1 = estimate_tokens(t0, old, items)[0]
        dropped = len(thinking)
        self.items, self.context_est = items, t1
        full = f"[harness] the context was {100 * t0 / window:.0f}% full, so the framework"
        if cut:
            note = (f"{full} cut the output of {len(cut)} earlier command{'s' * (len(cut) != 1)} (all but your last "
                    f"{AUTO_KEEP}); each says where its full output is.")
            note += " It also removed your reasoning from before the user's latest message." if dropped else ""
        else:                                             # every older output was cut before
            note = f"{full} removed your reasoning from before the user's latest message."
        self.notes.append(note)
        done = {"cut": len(cut), "chars": chars, "reasoning_dropped": dropped, "tokens_before": t0,
                "tokens_after_est": t1, "window": window}
        self.journal("context_managed", items=cut, **done)
        self.observe("context_managed", **done)
        self.save_transcript()
        self.save_meta()
        return done

    def _trim_outputs(self) -> dict[str, Any] | None:
        last = self.last_user_index()
        if last is None:
            return None
        old = self.items
        items, cut, chars = self._cut_results(last, 0, TRIMMED)
        if not cut:
            return None
        t0 = self.context_est or int(self.meta.get("last_context_tokens") or 0)
        t1, _, _ = estimate_tokens(t0, old, items)
        self.items, self.context_est = items, t1
        self.notes.append(f"[harness] the user trimmed the output of {len(cut)} earlier command"
                          f"{'s' * (len(cut) != 1)} to free context; each says where its full output is.")
        self.journal("trim", items=cut, chars=chars, tokens_before=t0 or None, tokens_after_est=t1)
        self.save_transcript()
        self.save_meta()
        return {"cut": len(cut), "chars": chars, "tokens_before": t0 or None, "tokens_after": t1}

    def load_transcript_if_edited(self, when: str = "before the call") -> None:
        """Adopt an edited transcript.json. Items appended since the file was written (this turn's model output and tool
        results, when the edit happened mid-turn through bash) are kept after the edited items."""
        p = self.h / "transcript.json"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            return
        if sha(raw) == self.transcript_sha:
            return
        tail = self.items[self.saved_len:]
        try:
            data = json.loads(raw.decode("utf-8"))
            items = data["items"] if isinstance(data, dict) else data
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError("expected {\"items\": [ {...}, ... ]}")
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"[harness] transcript.json was edited but could not be loaded ({exc}); the previous transcript is used.")
            self.transcript_sha = sha(raw)
            return
        before = self.saved_len
        old = self.items[:before]
        self.trace.edit(self.meta["turn"], when, old, items)
        self.items = items + tail
        self.transcript_sha = sha(raw)
        self.edited_pending = True
        self.meta["transcript_edits"] += 1
        kept = f"; the {len(tail)} items of the current turn were appended after them" if tail else ""
        self.notes.append(f"[harness] loaded your edited transcript.json ({before} -> {len(items)} items{kept}).")
        # tokens: the context before the edit (the last request's real input, or the previous edit's estimate when
        # two edits come before the next request), and an estimate of the edited context until the next request
        t0 = self.context_est or int(self.meta.get("last_context_tokens") or 0)
        t1, i0, i1 = estimate_tokens(t0, old, items)
        self.context_est = t1
        # the model viewing images (adding them, as the prompt says to) rather than editing what it has seen
        viewed = viewed_images(old, items) if when != "between turns" else None
        self.journal("transcript_edit", when=when, items_before=before, items_after=len(items), tail=len(tail),
                     bytes_before=self.saved_bytes, bytes_after=len(raw), tokens_before=t0 or None, tokens_after_est=t1,
                     images_before=i0, images_after=i1, viewed=viewed)
        self.observe("transcript_edit", when=when, before=before, after=len(items), bytes_before=self.saved_bytes,
                     bytes_after=len(raw), tokens_before=t0 or None, tokens_after_est=t1, images_before=i0,
                     images_after=i1, viewed=viewed)

    def sync(self) -> bool:
        """Between turns: take up what another Tenku process did with this session since this one last saved it
        (two terminals may have it open). That process saved its transcript and, with it, its hash in
        meta.json; a person's edit of transcript.json leaves meta.json as it was, and is taken up as an edit."""
        disk = read_json(self.state_dir / "meta.json", None)
        theirs = disk.get("transcript_sha") if isinstance(disk, dict) else None
        if not theirs or theirs == self.transcript_sha:
            return False
        try:
            if sha((self.h / "transcript.json").read_bytes()) != theirs:
                return False
        except FileNotFoundError:
            return False
        self.load_state()
        self.context_est = None
        return True

    def save_meta(self) -> None:
        self.meta["elapsed_s"] = round(now() - self.meta["t0"], 1)
        write_json(self.state_dir / "meta.json", self.meta)

    def load_state(self) -> bool:
        """Resume after a restart. Returns True when a previous state existed."""
        meta = read_json(self.state_dir / "meta.json", None)
        if not meta:
            return False
        self.meta.update(meta)
        self.edited_pending = bool(self.meta.get("transcript_edit_pending"))
        p = self.h / "transcript.json"
        if p.exists():
            raw = p.read_bytes()
            try:
                self.items = json.loads(raw.decode("utf-8"))["items"]
                self.transcript_sha = sha(raw)
            except Exception:  # noqa: BLE001
                good = self.state_dir / "transcript.last_good.json"
                self.items = json.loads(good.read_text(encoding="utf-8"))["items"]
                self.transcript_sha = ""
            self.saved_len = len(self.items)
        return True

    # ---- model ------------------------------------------------------------------------------------------------------ #
    def api_key(self) -> str | None:
        """The server's API key for the next call, or None: a local server usually needs none."""
        return _providers.api_key(self.cfg.get("api_key_env") or self.provider.api_key_env)

    def _retry_limit(self, key: str) -> int:
        value = self.cfg.get(key)
        default = DEFAULT_CONFIG[key]
        return min(100, max(0, int(default if value is None else value)))

    def _backoff(self, wait: float, reason: str, attempt: int, status: int | None = None, detail: str = "",
                 *, layer: str = "stream", max_retries: int | None = None) -> bool:
        # An explicitly configured legacy budget remains an additional cap on waits, not a request deadline.
        budget = self.cfg.get("retry_budget_s")
        if budget is not None and self._retry_waited + wait > float(budget):
            return False
        self.log(f"model call failed ({reason}); retrying in {wait:g}s ({layer} retry {attempt + 1})")
        self.observe("retry", reason=reason, status=status, wait_s=wait, attempt=attempt + 1,
                     detail=detail[:2000], layer=layer, max_retries=max_retries,
                     retry_at=time.time() + wait, waiting_for_network=layer == "connection")
        self._sleep(wait)
        self._retry_waited += wait
        if status == 429 or (status is not None and status >= 500):
            self.meta["throttle_waits"] += 1
            self.meta["throttle_wait_s"] += wait
        return True

    def _send_once(self, token: str | None) -> dict[str, Any]:
        t1 = now()
        self._req, self._summary = None, ""
        self._pending_summaries = []
        self._response_started = False
        try:
            out = self.provider.send(self, token)
        except BaseException as exc:
            self._outcome(False, latency_s=round(now() - t1, 3), error_type=type(exc).__name__,
                          status=getattr(exc, "status", None), code=getattr(exc, "code", None),
                          error=str(getattr(exc, "body", None) or exc))
            raise
        out["_latency_s"] = now() - t1
        self._outcome(True, latency_s=round(out["_latency_s"], 3), status=out.get("status"),
                      output=out.get("output"), usage=out.get("usage"),
                      **{k: out[k] for k in ("incomplete_details", "refusal", "stop_reason") if out.get(k)})
        for summary in self._pending_summaries:
            self.journal("reasoning", text=summary)
        self._pending_summaries = []
        return out

    def _send_request(self, token: str | None) -> dict[str, Any]:
        limit = self._retry_limit("request_max_retries")
        for attempt in range(limit + 1):
            self._check_cancel()
            try:
                return self._send_once(token)
            except _providers.HTTPStatusError as exc:
                err = ModelError(exc.status, exc.body)
                if exc.status < 500 or err.code in NON_RETRYABLE_CODES or attempt == limit \
                        or (exc.status == 500 and UNREADABLE_REQUEST.search(exc.body)):
                    raise
                wait = exc.retry_after if exc.retry_after is not None else retry_delay(attempt)
                if not self._backoff(wait, f"HTTP {exc.status}", attempt, exc.status, error_detail(exc.body),
                                     layer="request", max_retries=limit):
                    raise self._gave_up(err) from None
            except NETWORK_ERRORS as exc:
                self._check_cancel()
                if not network_error(exc):
                    raise
                cause = getattr(exc, "reason", exc)
                if isinstance(cause, ssl.SSLCertVerificationError):
                    raise ModelError(0, _connection_problem(exc)) from None
                if self._response_started:
                    raise StreamInterrupted(_connection_problem(exc)) from None
                local = refused_here(exc, self.cfg.get("api_base"))
                if local and attempt >= LOCAL_REFUSED_TRIES - 1:
                    raise self._gave_up(exc, local=True) from None
                if attempt == limit:
                    raise
                if not self._backoff(retry_delay(attempt), _connection_problem(exc), attempt,
                                     layer="request", max_retries=min(limit, 2) if local else limit):
                    raise self._gave_up(exc) from None
        raise AssertionError("request retry loop exhausted")

    def _gave_up(self, last: Exception | None, local: bool = False) -> ModelError:
        waited = f"after retrying for {self._retry_waited:.0f}s"
        if isinstance(last, ModelError):
            err = ModelError(last.status, last.body)
        elif local:
            from urllib.parse import urlparse
            where = urlparse(str(self.cfg.get("api_base") or ""))
            err = ModelError(0, f"nothing is listening at {where.netloc or where.path} (the connection was refused). "
                                "That address is on this machine: start the model server there (llama.cpp, vLLM, "
                                "Ollama, ...), or point api_base at the right port. Not retried for longer, because "
                                "waiting does not start a server")
        else:
            err = ModelError(0, _connection_problem(last))
        err.retried_s = self._retry_waited
        self.log(f"model call failed {waited}: {err}")
        return err

    def failure_text(self, exc: ModelError) -> str:
        """A failed model call in words the person can act on: who answered, what it means, the service's own
        message, and what to do; the raw body stays in the call trace."""
        from urllib.parse import urlparse
        host = urlparse(str(self.cfg.get("api_base") or "")).hostname or "the service"
        detail = error_detail(exc.body) if exc.status else exc.body
        # a sentence ends with a full stop, unless it ends with a link, which the stop would break when clicked
        detail = detail if detail.endswith((".", "!", "?")) or re.search(r"https?://\S+$", detail) else detail + "."
        env = self.cfg.get("api_key_env") or self.provider.api_key_env
        retried = f", still after retrying for {exc.retried_s:.0f}s" if exc.retried_s else ""
        status = exc.status
        if status == 0:
            return f"No answer from {host}{retried}: {detail}"
        if status == 401:
            return (f"{host} did not accept the API key (HTTP 401): {detail} Run {self.connect_hint} with the key the "
                    f"server was started with (--api-key), or set ${env}.")
        if status == 403:
            return f"{host} refused the request (HTTP 403): {detail}"
        if status == 404:
            return (f"{host} does not know the model {self.cfg.get('model')!s} or the address (HTTP 404): {detail} "
                    "Pick another model with /model, or check api_base.")
        if status == 413:
            return f"The request is too large for {host} (HTTP 413): {detail}"
        if status == 429:
            return f"{host} is limiting requests (HTTP 429){retried}: {detail}"
        if status >= 500:
            return f"{host} is failing (HTTP {status}){retried}: {detail}"
        if status == 200:
            return f"{host} sent a reply that could not be read{retried}: {detail}"
        return f"{host} answered HTTP {status}: {detail}"

    def call_model(self) -> dict[str, Any]:
        unreadable = retries = connection_retries = 0
        limit = self._retry_limit("stream_max_retries")
        self._retry_waited = 0.0
        last: Exception | None = None
        while True:
            self._check_cancel()
            retry_after, status, detail = None, None, ""
            try:
                return self._send_request(self.api_key())
            except json.JSONDecodeError as exc:
                self._check_cancel()
                unreadable += 1
                last = ModelError(200, f"the API returned a response that could not be parsed ({exc})")
                if unreadable > 1:
                    raise last from None
                reason, status = "the response could not be read", 200
            except _providers.HTTPStatusError as exc:
                self._check_cancel()
                last = ModelError(exc.status, exc.body)
                if last.code in NON_RETRYABLE_CODES:
                    raise last from None
                # HTTP 5xx has already used its request retries. Only server advice permits another batch.
                rate_limit = last.code in ("rate_limit_exceeded", "rate_limit_error")
                if not (exc.status in (408, 409) or (exc.status == 429 and rate_limit)
                        or (exc.status == 429 or exc.status >= 500) and exc.retry_after is not None):
                    raise self._gave_up(last) from None
                retry_after, status = exc.retry_after, exc.status
                reason, detail = f"HTTP {status}", error_detail(exc.body)
            except StreamFailure as exc:
                self._check_cancel()
                last = ModelError(200, exc.body)
                if exc.code in NON_RETRYABLE_CODES or image_input_error(exc.body):
                    raise last from None
                retry_after = exc.retry_after
                status, reason, detail = last.status, f"the stream failed ({exc.code})", error_detail(exc.body)
            except StreamInterrupted as exc:
                self._check_cancel()
                last, reason = exc, _connection_problem(exc)
                detail = str(exc)
            except Cancelled:
                raise
            except NETWORK_ERRORS as exc:
                self._check_cancel()
                last, reason = exc, _connection_problem(exc)
                if refused_here(exc, self.cfg.get("api_base")):
                    raise self._gave_up(exc, local=True) from None
                if not network_error(exc):
                    raise
                # Timeouts have a bounded stream budget; a lost network can recover without a new user turn.
                if connection_failure(exc) and self.cfg.get("unbounded_connection_retries", True):
                    wait = min(CONNECTION_RETRY_DELAY_S * 2 ** min(connection_retries, 4), 60.0)
                    if not self._backoff(wait, reason, connection_retries, detail=reason, layer="connection"):
                        break
                    connection_retries += 1
                    continue
            except Exception:
                self._check_cancel()
                raise
            self._check_cancel()
            if retries >= limit:
                break
            wait = retry_after if retry_after is not None else retry_delay(retries)
            if not self._backoff(wait, reason, retries, status, detail, max_retries=limit):
                break
            retries += 1
        raise self._gave_up(last)

    def sending(self, body: dict[str, Any], key: str) -> None:
        """Called by the provider with the request exactly as it is about to go out; `key` names its item list."""
        self._req = self.trace.request(body, key, self.meta["turn"])

    def _outcome(self, ok: bool, **fields: Any) -> None:
        if self._req is not None:
            self.trace.response(self._req, ok, **fields)

    def account(self, resp: dict[str, Any]) -> None:
        u = resp.get("usage") or {}
        inp = int(u.get("input_tokens") or 0)
        cached = int(((u.get("input_tokens_details") or {}).get("cached_tokens")) or 0)
        written = int(((u.get("input_tokens_details") or {}).get("cache_write_tokens")) or 0)
        out = int(u.get("output_tokens") or 0)
        reasoning = int(((u.get("output_tokens_details") or {}).get("reasoning_tokens")) or 0)
        m = self.meta
        m["model_calls"] += 1
        m["input_tokens"] += inp
        m["cached_tokens"] += cached
        m["cache_write_tokens"] = m.get("cache_write_tokens", 0) + written
        m["output_tokens"] += out
        m["reasoning_tokens"] += reasoning
        m["last_context_tokens"] = inp
        self.context_est = None
        m["model_latency_s"] = round(m["model_latency_s"] + float(resp.get("_latency_s") or 0), 1)
        timings = resp.get("timings")
        if timings:                                         # a server that says how long its work took (llama.cpp)
            served = m.setdefault("server", {})
            for k in ("prompt_tokens", "prompt_s", "output_tokens", "output_s"):
                served[k] = round(served.get(k, 0) + timings[k], 3)
            m["last_timings"] = timings
        self.journal("model_call", request=self._req, model=resp.get("model"), request_model=self.cfg.get("model"),
                     status=resp.get("status"), input_tokens=inp, cached_tokens=cached,
                     cache_write_tokens=written, output_tokens=out, reasoning_tokens=reasoning,
                     latency_s=round(float(resp.get("_latency_s") or 0), 1), incomplete=resp.get("incomplete_details"),
                     **({"timings": timings} if timings else {}))
        if timings:
            self.observe("timings", context_tokens=inp, **timings)

    # ---- tools ------------------------------------------------------------------------------------------------------ #
    def out_path(self, k: int) -> Path:
        return self.out_dir / f"t{self.meta['turn']:03d}_c{k}.txt"

    def tool_bash(self, args: dict[str, Any], k: int) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):   # no command before the snapshot it could be undone to
            self._check_cancel()
        cmd = str(args.get("command") or "")
        raw_timeout = args.get("timeout_s") if args.get("timeout_s") is not None else (
            self.cfg.get("bash_timeout_s") or 120)
        try:
            timeout = int(float(raw_timeout))
        except (TypeError, ValueError):
            return f"bash: timeout_s must be a number of seconds, got {json.dumps(raw_timeout)[:200]}; the command was not run"
        if timeout < 1 or timeout > 86400:
            return f"bash: timeout_s must be between 1 and 86400 seconds, got {timeout}; the command was not run"
        cwd = self.cfg.get("workdir") or "/app"
        Path(cwd).mkdir(parents=True, exist_ok=True)
        outfile = self.out_path(k)
        env = _shellenv.filter_env(dict(os.environ), self.cfg.get("shell_environment_policy"))
        env["TENKU_SESSION"] = str(self.h)
        if self.pre_bash_hook:
            blocked = self.pre_bash_hook(cmd)
            if blocked:
                return f"bash: blocked by hook: {blocked}"
        t1 = now()
        shell = shutil.which("bash") or shutil.which("sh") or "bash"
        with open(outfile, "wb") as f:
            f.write(f"$ {cmd}\n".encode())
            f.flush()
            argv = [shell, "-lc", cmd]
            p = subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True, env=env)
            with self._cancel_lock:
                self._proc = p
                cancelled = self._cancel.is_set()
            if cancelled:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            killed = False
            try:
                rc = p.wait(timeout=timeout)
            except KeyboardInterrupt:          # the person interrupted: the command's own session never sees Ctrl-C
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
                raise
            except subprocess.TimeoutExpired:
                killed = True
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                rc = p.wait()
            finally:
                with self._cancel_lock:
                    self._proc = None
        self._check_cancel()                   # cancel() killed it: the turn ends, the output is not shown to the model
        dur = now() - t1
        if self.post_bash_hook:
            try:
                self.post_bash_hook(cmd, rc, dur)
            except Exception:  # noqa: BLE001
                pass
        size = outfile.stat().st_size
        with open(outfile, "rb") as f:
            if size <= 4_000_000:
                raw = f.read()
            else:
                raw = f.read(2_000_000) + f"\n…[{size - 4_000_000} bytes omitted here; full output: {outfile}]…\n".encode()
                f.seek(size - 2_000_000)
                raw += f.read()
        text = raw.decode("utf-8", errors="replace")
        prefix = f"$ {cmd}\n"
        text = text[len(prefix):] if text.startswith(prefix) else text
        self.meta["bash_calls"] += 1
        self.journal("tool_result", tool="bash", exit_code=rc, killed=killed, duration_s=round(dur, 1), chars=len(text), output=str(outfile))
        shown = truncate_middle(text, int(self.cfg.get("tool_output_max_chars") or 40000), str(outfile))
        tail = f"[killed after {timeout}s timeout]" if killed else f"[exit {rc}, {dur:.1f}s]"
        return (shown.rstrip("\n") + "\n" if shown.strip() else "") + tail

    @contextlib.contextmanager
    def _session_lock(self) -> Iterator[None]:
        """Advisory lock per session directory so two processes (e.g. two terminals) cannot corrupt one session."""
        if fcntl is None:
            yield
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / "session.lock", "a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SessionBusy(f"session {self.h.name} is already running in another Tenku process") from None
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    # ---- loop ----------------------------------------------------------------------------------------------------------- #
    def status_line(self) -> str:
        m = self.meta
        window = f" / {int(self.cfg['context_window']):,}" if self.cfg.get("context_window") else ""
        return (f"[harness] turn {m['turn']} | context {m['last_context_tokens']:,}{window} tokens | total in {m['input_tokens']:,} "
                f"(cached {m['cached_tokens']:,}) out {m['output_tokens']:,} | "
                f"{(now() - m['t0']) / 60:.1f} min elapsed")

    def finish(self, status: str, summary: str) -> None:
        self.meta["status"] = status
        self.meta["finish_summary"] = summary
        (self.log_dir / "result.md").write_text(f"# {status}\n\n{summary}\n", encoding="utf-8")
        self.journal("finish", status=status, summary=summary[:2000])
        self.save_transcript()
        self.save_meta()
        self.log(f"finished: {status} after {self.meta['turn']} turns")

    def start(self) -> bool:
        """Load state, config and prompt. Returns whether an earlier run of this session was resumed."""
        resumed = self.load_state()
        self.load_config()
        self.provider = _providers.get(self.cfg.get("provider"))
        self.load_prompt()
        self.meta["src_hash"] = src_hash(RUNTIME_DIR)   # the code running now is what is on disk
        if resumed:
            self.repair_tool_pairs()
        return resumed

    def run(self) -> int:
        """Headless: work on task.md until the model replies without a tool call or a stop condition is reached."""
        with self._session_lock():
            resumed = self.start()
            if not resumed:
                tf = self.h / "task.md"
                task = tf.read_text(encoding="utf-8") if tf.exists() else "No task given."
                self.items = [self.provider.user([{"type": "input_text", "text": task}])]
                self.save_transcript()
                self.log(f"start: model={self.cfg['model']} effort={self.cfg['reasoning_effort']} "
                         f"api={self.cfg['api_base']}")
            else:
                self.log(f"resumed at turn {self.meta['turn']} ({len(self.items)} items)")
            status, summary = self.run_turn(interactive=False)
            self.finish(status, summary)
            return 1 if status == "error" else 0

    def add_user_context(self, text: str) -> None:
        """Interactive, between turns: something the person shares without asking for a turn (e.g. `!command`)."""
        self.load_transcript_if_edited(when="between turns")
        self.items.append(self.provider.user([{"type": "input_text", "text": valid_text(text)}]))
        self.journal("user", text=text, context_only=True)
        self.save_transcript()

    def submit(self, text: str, images: list[dict[str, Any]] | None = None,
               clear_cancel: bool = True) -> tuple[str, str]:
        """Interactive: add the person's message (and any images) and run one turn. Returns (status, summary or reply
        text)."""
        with self._session_lock():
            if clear_cancel:
                self.reset_cancel()
            self._check_cancel()
            self.sync()
            self.load_transcript_if_edited(when="between turns")    # e.g. edited by the person with /context
            self.flush_notes()
            self.items.append(self.provider.user([{"type": "input_text", "text": valid_text(text)}, *(images or [])]))
            self.journal("user", text=text, images=len(images or []))
            self.meta["status"] = "running"
            self.save_transcript()
            status, summary = self.run_turn(interactive=True)
            self.meta["status"] = "idle" if status in ("replied", "done") else status
            self.meta["finish_summary"] = None if status in ("replied", "done") else summary
            if status == "error":
                self.journal("turn_end", status=status, summary=summary)
            self.save_meta()
            return status, summary

    def interrupted(self) -> None:
        """The person stopped the turn. Close tool calls left without a result so the transcript stays valid."""
        for call_id in self.provider.open_calls(self.items):
            self.items.append(self.provider.tool_result(call_id, "[interrupted by the user before this finished]"))
        self.notes.append("[harness] the user interrupted your previous turn.")
        self.journal("interrupt")
        self.meta["status"] = "idle"
        self._cancel.clear()
        self.save_transcript()
        self.save_meta()

    def run_turn(self, interactive: bool = False) -> tuple[str, str]:
        """Call the model and run its tools until the turn ends; returns (status, summary). A turn ends when the model
        replies without a tool call (summary = the reply; status "done" headless, "replied" interactive) or a stop
        condition is reached."""
        empty_replies = 0
        while True:
            m = self.meta
            if m["turn"] >= int(self.cfg.get("max_turns") or 10**9):
                return "stopped_max_turns", f"max_turns={self.cfg.get('max_turns')} reached"
            self._check_cancel()
            self.load_transcript_if_edited()
            self.manage_context()
            self.flush_notes()
            for text, images in self.take_pending():
                self.items.append(self.provider.user([{"type": "input_text", "text": valid_text(text)}, *images]))
                self.journal("user", text=text, queued=True, images=len(images))
                self.observe("delivered", text=text, images=images)
            m["turn"] += 1
            self.observe("model_call", turn=m["turn"])
            try:
                resp = self.call_model()
            except ModelError as exc:
                # An effort validation error cannot be repaired by rewriting the conversation or dropping thinking.
                if exc.status == 400 and re.search(r"\beffort\b|\breasoning_effort\b", exc.body, re.I):
                    return "error", self.failure_text(exc)
                # Before taking back an edit: the calls are what the server refused, edited or not.
                repair = getattr(self.provider, "repair_arguments", None)
                if exc.status in EDIT_REJECTED and BAD_ARGUMENTS.search(exc.body) and repair and repair(self.items):
                    self.journal("arguments_repair", error=exc.body[:1500])
                    self.save_transcript()
                    self.save_meta()
                    continue
                # A local server answers 500 for a request it cannot read (llama.cpp: an image that is not base64).
                if exc.status in EDIT_REJECTED and (self.state_dir / "transcript.last_good.json").exists() \
                        and self.edited_pending:
                    good = json.loads((self.state_dir / "transcript.last_good.json").read_text(encoding="utf-8"))["items"]
                    self.items = good
                    self.append_note(f"[harness] the API rejected your edited transcript (HTTP {exc.status}); the last "
                                     f"accepted transcript was restored. Error: {exc.body[:1500]}")
                    self.journal("transcript_revert", error=exc.body[:1500])
                    self.edited_pending = False
                    self.save_transcript()
                    self.save_meta()
                    continue
                if exc.status == 400 and UNPAIRED.search(exc.body) and self.repair_tool_pairs():
                    continue
                if (((exc.status == 400 and re.search(r"image|vision|multimodal", exc.body, re.I))
                     or (exc.status == 200 and image_input_error(exc.body)))
                        and self.provider.strip_images(self.items)):
                    # A rejected image part poisons every later request, including crash resumes: drop the attachments
                    # and keep going rather than losing the run.
                    # strip_images already leaves the existing rejection marker in place of each image.
                    if exc.status == 400:
                        self.append_note("[harness] the API rejected an attached image (HTTP 400), so every "
                                         "image attached so far was removed from your transcript. Inspect such "
                                         "files with bash before viewing them. Error: " + exc.body[:1000])
                    self.journal("image_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                if (exc.status == 400 and re.search(r"reasoning|encrypted|thinking|signature|thought", exc.body, re.I)
                        and self.provider.strip_reasoning(self.items)):
                    # Another model's reasoning (after /model) can break a chat template that renders it.
                    self.append_note("[harness] the API rejected earlier reasoning items (HTTP 400), so "
                                     "they were removed from your transcript. Error: " + exc.body[:1000])
                    self.journal("reasoning_strip", error=exc.body[:1000])
                    self.save_transcript()
                    self.save_meta()
                    continue
                if exc.code == "context_length_exceeded" or CONTEXT_FULL.search(exc.body):
                    window = f" of {int(self.cfg['context_window']):,}" if self.cfg.get("context_window") else ""
                    return "context_full", (f"the context no longer fits the model's window{window} tokens "
                                            f"(last request: {m['last_context_tokens']:,} tokens before this turn)")
                return "error", self.failure_text(exc)
            self.edited_pending = False      # the API accepted what we sent
            self.account(resp)
            refused = self.handle_refusal(resp)
            if refused:
                self.save_transcript()
                self.save_meta()
                return "stopped_refusal", refused
            new_items, calls, reply = self.provider.digest(resp, bool(self.cfg.get("keep_reasoning_items", True)))
            if not calls and not reply.strip() and resp.get("status") != "incomplete":
                # A completed API request can still contain no answer. Retry without adding empty assistant turns
                # or extra harness notes to the context; the trace and usage keep every attempt.
                empty_replies += 1
                self.items.extend(item for item in new_items if item.get("role") == "user")
                self.save_transcript()
                self.save_meta()
                if empty_replies >= 3:
                    return "error", ("the model returned no assistant text or tool calls in 3 consecutive responses; "
                                     "no final answer was received")
                self.log(f"model returned no assistant text or tool calls; retrying in {RETRY_DELAY_S:g}s "
                         f"({empty_replies}/2)")
                self.observe("retry", reason="the model sent an empty reply", status=None, wait_s=RETRY_DELAY_S,
                             attempt=empty_replies, max_retries=2, layer="empty")
                self._sleep(RETRY_DELAY_S)
                continue
            empty_replies = 0
            self.items.extend(new_items)
            if resp.get("status") == "incomplete":
                self.notes.append(f"[harness] the model response was cut off: {json.dumps(resp.get('incomplete_details'))}")
            if reply:
                self.journal("assistant", text=reply)
            for k, call in enumerate(calls, 1):
                self._check_cancel()
                name = call.get("name")
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raw = str(call.get("arguments"))
                    args, result = {}, (f"{name}: arguments are not valid JSON ({exc}); nothing was run. Received: "
                                        f"{raw[:500]}{'…' if len(raw) > 500 else ''}")
                else:
                    result = call.get("invalid") or invalid_arguments(name, args)
                m["tool_calls"] += 1
                self.journal("tool_call", tool=name, args=json.dumps(args, ensure_ascii=False))   # whole: replay and traces need it
                # output: where a bash command's output is being written, for a display to show it as it comes
                self.observe("tool_start", name=name, args=args,
                             output=str(self.out_path(k)) if name == "bash" and result is None else None)
                if result is None:
                    try:
                        if name == "bash":
                            result = self.tool_bash(args, k)
                        else:
                            result = f"unknown tool {name}"
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001  -- a tool error is the model's to see, not a crash
                        result = f"{name}: the tool call failed ({exc.__class__.__name__}: {exc})"
                        self.journal("tool_error", tool=name, error=result[:3000])
                self.items.append(self.provider.tool_result(call.get("call_id"), result))
                self.observe("tool_end", name=name, args=args, result=result)
            self.load_transcript_if_edited(when="mid-turn")   # edited through bash during this turn: keep the edit
            self.flush_notes()                                 # so transcript.json is exactly what the next call sends
            if self.cfg.get("status_line", True):
                self.append_note(self.status_line())
            self.save_transcript()
            self.save_meta()
            self.log(self.status_line()[10:] + f" | {len(calls)} tool calls | {len(self.items)} items")
            # A reply cut off by the output limit is not the model's decision to stop: it gets another call.
            if not calls and resp.get("status") != "incomplete":
                return ("replied" if interactive else "done"), reply
