"""The model API: how the transcript is sent to a model server and how the reply is added back to it.

Tenku speaks one API, OpenAI-compatible Chat Completions, which llama.cpp, vLLM, Ollama, LM Studio and most other
local model servers serve. The transcript is kept in that API's native format, so what the model edits in
transcript.json is what is sent. The agent loop only uses this interface:

  image_part                  what an image is called in this API's transcript format (fills {image_part} in the prompt)
  user(parts)                 a user message from Tenku's parts (input_text / input_image)
  note(text)                  a harness note or status line; add_note(agent, text) appends one where the API allows
  tool_result(call_id, text)  the result of one tool call
  digest(resp)                (items to append, tool calls, reply text) from a normalized response
  open_calls(items)           call IDs that have no result yet (after an interrupt)
  pair_calls(items, text)     give every call without a result an error result in place (after a crash); returns count
  strip_images / strip_reasoning(items)   recoveries after the API rejects an image or a reasoning item
  send(agent, token)          one model call; returns the normalized response or raises

A normalized response is a dict with "output" (the assistant message), "usage" in Tenku's shape
(input_tokens incl. cached, input_tokens_details.cached_tokens / cache_write_tokens, output_tokens), "status"
("completed" or "incomplete"), "incomplete_details" and "model".

It is Tenku's own code: HTTP goes through httpx2 (net.py), and no vendor SDK is used.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator

import httpx2

from . import auth as _auth
from . import net

CHAT = "openai-chat"


class StreamFailure(Exception):
    """The stream reported a failure (an `error` chunk) after the HTTP 200."""

    def __init__(self, code: str | None, body: str, retry_after: float | None = None):
        super().__init__(f"{code or 'error'}: {body[:2000]}")
        self.code = code
        self.body = body
        self.retry_after = retry_after
        if retry_after is None:
            try:
                data = json.loads(body)
                error = data.get("error") or data
                self.retry_after = _retry_after({"Retry-After": float(error["retry_after_ms"]) / 1000})
            except (ValueError, TypeError, KeyError, AttributeError):
                pass


class StreamInterrupted(Exception):
    """The stream ended before its final event; the request did not succeed."""


def iter_sse(lines: Any) -> Iterator[tuple[str | None, str]]:
    """(event, data) pairs from server-sent-event lines (str or bytes). Kept rather than httpx2's EventSource, which
    insists on a text/event-stream Content-Type that not every server sends."""
    event: str | None = None
    data: list[str] = []
    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw).rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)




def check_json_reply(data: Any, complete: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """A non-streamed reply that came with HTTP 200. Some services (gateways, compatible APIs) report failures in a
    200 body, or a connection cut short leaves a body that parses but is not a finished response: an "error" body is
    a StreamFailure, anything *complete* does not accept a StreamInterrupted, so the call is retried rather than a
    partial reply kept in the transcript."""
    if not isinstance(data, dict):
        raise StreamInterrupted(f"the API returned {type(data).__name__} instead of a response object")
    if data.get("error"):
        err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
        raise StreamFailure(err.get("code") or err.get("type"), json.dumps({"error": err}))
    if not complete(data):
        raise StreamInterrupted("the API returned an unfinished response: " + json.dumps(data)[:500])
    return data


class HTTPStatusError(Exception):
    """An API answered with an error status. call_model turns it into a ModelError and decides on retries."""

    def __init__(self, status: int, body: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}")
        self.status, self.body, self.retry_after = status, body, retry_after


def _retry_after(headers: Any) -> float | None:
    raw = headers.get("Retry-After") if headers else None
    if raw is None and headers:
        raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(str(raw)).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def response_timeout(agent: Any) -> float:
    value = agent.cfg.get("stream_idle_timeout_ms")
    return max(0.001, float(300000 if value is None else value) / 1000)




def _text(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    return "".join(p.get("text", "") for p in parts or [] if isinstance(p, dict) and p.get("type") in ("text", "output_text"))


IMAGE_REMOVED = "[harness] an attached image was removed because the API rejected it as invalid image data]"


def _post(agent: Any, url: str, headers: dict[str, str], body: dict[str, Any], read_stream: Any) -> dict[str, Any]:
    """POST a JSON body; read a stream when one was asked for (some servers send no Content-Type), else JSON."""
    try:
        with net.SocketTracker(agent) as tracker, net.client(url, response_timeout(agent), tracker) as http:
            # UTF-8 as is, not \u escapes: a lone surrogate (a file name that is not UTF-8) becomes "?" here
            # instead of an escape that makes a server refuse the whole request.
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8", errors="replace")
            with http.stream("POST", url, headers=headers, content=raw) as resp:
                if resp.status_code >= 400:
                    raise HTTPStatusError(resp.status_code, resp.read().decode("utf-8", "replace"),
                                          _retry_after(resp.headers))
                agent._response_started = True
                agent._resp = resp
                try:
                    ctype = resp.headers.get("Content-Type") or ""
                    if "event-stream" in ctype or (body.get("stream") and "json" not in ctype):
                        try:
                            return read_stream(resp.iter_lines())
                        except StreamFailure as exc:
                            if exc.retry_after is None:
                                exc.retry_after = _retry_after(resp.headers)
                            raise
                    return json.loads(resp.read().decode("utf-8"))
                finally:
                    agent._resp = None
    except httpx2.TransportError as exc:
        agent._check_cancel()                     # a call cut by cancel() surfaces as a transport error
        raise net.translate(exc) from None


# ----------------------------------------------------------------------------------------------------------------- #
_INTERLEAVED_RE = re.compile(
    r"^(?:deepseek-(?:reasoner|r\d|v3\.2|v[4-9]|flash)|kimi-k[2-9]|glm-(?:4\.[5-9]|[5-9])|"
    r"minimax-m[2-9]|qwen[3-9]|qwq)", re.I)
_MISTRAL_MODELS = ("mistral", "codestral", "devstral", "ministral", "pixtral")


def _model_slug(model: Any) -> str:
    """The model's own name, without a folder or quantization tag: models/Qwen4-35B@q4 -> qwen4-35b."""
    return str(model or "").lower().rsplit("/", 1)[-1].split("@", 1)[0]


def _chat_sends_reasoning(setting: Any, slug: str) -> tuple[bool, bool]:
    """(send_reasoning, fill_empty_on_tool_calls). DeepSeek, Kimi, GLM, MiniMax and Qwen models expect earlier
    `reasoning_content` back during tool-call turns (DeepSeek and Kimi templates fail without it). Other servers
    and templates often reject unknown fields on assistant messages."""
    fill_empty = bool(re.match(r"^(?:deepseek-(?:reasoner|r\d|v[4-9])|kimi-k[2-9]|glm-)", slug))
    if setting in (True, "on", "true", "always"):
        return True, fill_empty
    if setting in (False, "off", "false", "never"):
        return False, False
    return bool(_INTERLEAVED_RE.match(slug)), fill_empty


def _json_object(raw: Any) -> bool:
    if raw in (None, ""):
        return True                         # sent as {}
    try:
        return isinstance(json.loads(raw) if isinstance(raw, str) else raw, dict)
    except (TypeError, ValueError):
        return False


def _chat_effort(effort: Any, slug: str, levels: Any = None) -> dict[str, Any]:
    """The effort as `reasoning_effort`. *levels* is what the model's server listed (llama.cpp's /props): then those,
    and only those, are sent, whatever the model is called; without a list, only to models known to take it.
    `request_extra` overrides this field."""
    if not effort:
        return {}
    eff = str(effort)
    if isinstance(levels, list):
        return {"reasoning_effort": eff} if eff in levels else {}
    return {"reasoning_effort": eff} if slug.startswith(("qwen3", "qwen4", "gpt-oss")) else {}


def _mistral_id(raw: Any, mapping: dict[str, str]) -> str:
    s = str(raw or "")
    if s in mapping:
        return mapping[s]
    clean = "".join(ch for ch in s if ch.isalnum())
    digest = hashlib.sha256(s.encode("utf-8")).hexdigest()
    cand = (clean[:9] if len(clean) >= 9 else (clean + digest)[:9]) or "call00001"
    used = set(mapping.values())
    while cand in used:
        cand = hashlib.sha256((cand + "x").encode("utf-8")).hexdigest()[:9]
    mapping[s] = cand
    return cand


class Chat:
    """OpenAI-compatible Chat Completions (llama.cpp, vLLM, Ollama, LM Studio, ...). The transcript is the `messages`
    list without the system message, which comes from prompt.md."""

    name = CHAT
    api_base = ""                 # no default: `tenku connect` sets the server's address
    api_key_env = "TENKU_API_KEY"
    image_part = 'an image_url part ({"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}})'

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        if all(p.get("type") == "input_text" for p in parts):
            return {"role": "user", "content": "".join(p.get("text", "") for p in parts)}
        content = []
        for p in parts:
            if p.get("type") == "input_image":
                content.append({"type": "image_url", "image_url": {"url": p.get("image_url")}})
            else:
                content.append({"type": "text", "text": p.get("text", "")})
        return {"role": "user", "content": content}

    def note(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def add_note(self, agent: Any, text: str) -> None:
        agent.items.append(self.note(text))

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": call_id, "content": output}

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Missing tool messages go right after their assistant message, which must be followed by tool messages."""
        missing = set(self.open_calls(items))
        added = 0
        i = 0
        while i < len(items):
            ids = [c.get("id") for c in items[i].get("tool_calls") or []] if items[i].get("role") == "assistant" else []
            new = [{"role": "tool", "tool_call_id": c, "content": text} for c in ids if c in missing]
            items[i + 1:i + 1] = new
            added += len(new)
            i += 1 + len(new)
        return added

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        msg = dict(resp.get("output") or {"role": "assistant", "content": ""})
        if not keep_reasoning:
            for k in ("reasoning_content", "reasoning"):
                msg.pop(k, None)
        calls = [{"call_id": c.get("id"), "name": (c.get("function") or {}).get("name"),
                  "arguments": (c.get("function") or {}).get("arguments") or "{}"} for c in msg.get("tool_calls") or []]
        if msg.get("tool_calls"):
            msg["tool_calls"] = [{**c, "function": dict(c.get("function") or {})} for c in msg["tool_calls"]]
            self.repair_arguments([msg])
        return [msg], calls, _text(msg.get("content"))

    @staticmethod
    def repair_arguments(items: list[dict[str, Any]]) -> int:
        """Tool calls whose arguments are not a JSON object get {} in their place. A server that renders earlier
        calls through the model's chat template (llama.cpp) parses them and refuses the whole conversation, every
        request after, over one call the model wrote badly; the call's result says what it had sent."""
        repaired = 0
        for it in items:
            for c in it.get("tool_calls") or [] if isinstance(it, dict) and it.get("role") == "assistant" else []:
                fn = c.get("function") if isinstance(c, dict) else None
                if isinstance(fn, dict) and not _json_object(fn.get("arguments")):
                    fn["arguments"] = "{}"
                    repaired += 1
        return repaired

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        answered = {i.get("tool_call_id") for i in items if i.get("role") == "tool"}
        return [c.get("id") for i in items if i.get("role") == "assistant" for c in i.get("tool_calls") or []
                if c.get("id") not in answered]

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if isinstance(it.get("content"), list):
                new = []
                for part in it["content"]:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        removed += 1
                        new.append({"type": "text", "text": IMAGE_REMOVED})
                    else:
                        new.append(part)
                it["content"] = new
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            for key in ("reasoning_content", "reasoning"):
                if key in it:
                    del it[key]
                    removed += 1
        return removed

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in specs]

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        slug = _model_slug(cfg.get("model"))
        send_reasoning, fill_empty = _chat_sends_reasoning(cfg.get("send_reasoning", "auto"), slug)
        mistral = slug.startswith(_MISTRAL_MODELS)     # Mistral's templates take 9-character tool call IDs
        id_map: dict[str, str] = {}
        messages: list[dict[str, Any]] = [{"role": "system", "content": agent.prompt}]
        for it in agent.items:
            role = it.get("role")
            if role == "assistant":
                m = dict(it) if send_reasoning else {
                    k: v for k, v in it.items() if k not in ("reasoning_content", "reasoning")}
                has_reasoning = bool(m.get("reasoning_content") or m.get("reasoning"))
                if not m.get("content") and not m.get("tool_calls") and not (send_reasoning and has_reasoning):
                    continue                # nothing to send (a cut-off reply); most APIs reject it
                if m.get("content") is None:
                    m["content"] = ""       # several OpenAI-compatible servers reject null assistant content
                if send_reasoning and fill_empty and m.get("tool_calls") and "reasoning_content" not in m:
                    m["reasoning_content"] = str(m.get("reasoning") or "")
                if mistral and m.get("tool_calls"):
                    m["tool_calls"] = [{**tc, "id": _mistral_id(tc.get("id"), id_map)} for tc in m["tool_calls"]]
                messages.append(m)
            elif role == "tool" and mistral:
                messages.append({**it, "tool_call_id": _mistral_id(it.get("tool_call_id"), id_map)})
            else:
                if mistral and role == "user" and messages and messages[-1].get("role") == "tool":
                    messages.append({"role": "assistant", "content": "Done."})
                messages.append(it)
        stream = bool(cfg.get("stream", True))
        body: dict[str, Any] = {**({"model": cfg["model"]} if cfg.get("model") else {}), "messages": messages,
                                "tools": self.tools(agent.tools), "stream": stream}
        if stream and not getattr(agent, "_no_stream_options", False):
            body["stream_options"] = {"include_usage": True}
        if stream and cfg.get("server_progress"):
            body["return_progress"] = True                    # llama.cpp: chunks while it reads the prompt
        if cfg.get("max_output_tokens"):
            body["max_tokens"] = int(cfg["max_output_tokens"])
        body.update(_chat_effort(cfg.get("reasoning_effort"), slug, cfg.get("reasoning_levels")))
        body.update(cfg.get("request_extra") or {})            # explicit user fields always win
        return body

    def send(self, agent: Any, token: str | None) -> dict[str, Any]:
        if not agent.cfg.get("api_base"):
            raise HTTPStatusError(400, json.dumps({"error": {"message": "no model server is set up: run `tenku "
                                                             "connect`, or set api_base in config.json"}}))
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = str(agent.cfg["api_base"]).rstrip("/") + "/chat/completions"
        body = self.body(agent)
        agent.sending(body, "messages")
        try:
            out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
        except HTTPStatusError as exc:
            if exc.status == 400 and "stream_options" in exc.body and body.get("stream_options"):
                agent._no_stream_options = True
                body = self.body(agent)
                agent.sending(body, "messages")
                out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
            else:
                raise
        if isinstance(out, dict) and "output" in out and "usage" in out:   # assembled by read_stream
            return out
        # A service that ignored "stream" answers with one JSON response, which must be a finished one.
        return self.from_json(check_json_reply(out, lambda d: bool(d.get("choices")) and isinstance(
            (d["choices"][0] or {}).get("message"), dict) and (d["choices"][0] or {}).get("finish_reason") is not None))

    def from_json(self, data: dict[str, Any]) -> dict[str, Any]:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        out: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            out["tool_calls"] = msg["tool_calls"]
        if msg.get("reasoning_content") or msg.get("reasoning"):
            out["reasoning_content"] = msg.get("reasoning_content") or msg.get("reasoning")
        return {"output": out, "usage": self.usage(data.get("usage") or {}), "model": data.get("model"),
                "timings": self.timings(data.get("timings")),
                "status": "incomplete" if choice.get("finish_reason") == "length" else "completed",
                "refusal": {"type": "refusal"} if msg.get("refusal") or choice.get("finish_reason") == "content_filter"
                else None,
                "incomplete_details": {"reason": "length"} if choice.get("finish_reason") == "length" else None}

    @staticmethod
    def timings(t: Any) -> dict[str, Any] | None:
        """llama.cpp's `timings` of a reply, in Tenku's names: the prompt tokens it processed (prompt_tokens) and
        took from its cache (cached_tokens), the tokens it generated (output_tokens), and the seconds each took.
        None from a server that sends none."""
        if not isinstance(t, dict) or "prompt_n" not in t:
            return None
        try:
            return {"prompt_tokens": int(t.get("prompt_n") or 0), "prompt_s": float(t.get("prompt_ms") or 0) / 1000,
                    "cached_tokens": int(t.get("cache_n") or 0), "output_tokens": int(t.get("predicted_n") or 0),
                    "output_s": float(t.get("predicted_ms") or 0) / 1000}
        except (TypeError, ValueError):
            return None

    @staticmethod
    def usage(u: dict[str, Any]) -> dict[str, Any]:
        details = u.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or u.get("prompt_cache_hit_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)
        out: dict[str, Any] = {
            "input_tokens": int(u.get("prompt_tokens") or 0),
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
            "output_tokens": int(u.get("completion_tokens") or 0),
            "output_tokens_details": {"reasoning_tokens": int(
                (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)},
        }
        return out

    def read_stream(self, lines: Any, agent: Any) -> dict[str, Any]:
        content, reasoning, model, finish = "", "", None, None
        calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        timings = None
        done = False
        started_reasoning = False
        refused = False
        for _event, data in iter_sse(lines):
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                err = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
                raise StreamFailure(err.get("code") or err.get("type"), json.dumps({"error": err}))
            model = chunk.get("model") or model
            if chunk.get("usage"):
                usage = chunk["usage"]
            timings = chunk.get("timings") or timings          # llama.cpp: with the last chunks
            progress = chunk.get("prompt_progress")
            if isinstance(progress, dict):
                agent._on_stream("prompt.progress", {k: progress.get(k) for k in ("total", "cache", "processed")})
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                refused = refused or bool(delta.get("refusal"))
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    piece = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(piece, str):
                        if not started_reasoning:
                            started_reasoning = True
                            agent._on_stream("response.reasoning_summary_part.added", {})
                        reasoning += piece
                        agent._on_stream("response.reasoning_summary_text.delta", {"delta": piece})
                if delta.get("content"):
                    content += delta["content"]
                    agent._on_stream("response.output_text.delta", {"delta": delta["content"]})
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(int(tc.get("index", len(calls))),
                                            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += fn.get("name") or ""
                    slot["function"]["arguments"] += fn.get("arguments") or ""
                    # Keep a server's own tool-call fields: a template may need them back.
                    for k, v in tc.items():
                        if k not in ("index", "id", "type", "function") and v is not None:
                            if isinstance(v, dict) and isinstance(slot.get(k), dict):
                                slot[k] = {**slot[k], **v}
                            else:
                                slot[k] = v
                finish = choice.get("finish_reason") or finish
        if not done and finish is None:
            raise StreamInterrupted("the stream ended before its final chunk")
        if started_reasoning:
            agent._on_stream("response.reasoning_summary_part.done", {})
        agent._on_stream("response.output_item.done", {})
        agent._on_stream("response.completed", {})
        msg: dict[str, Any] = {"role": "assistant", "content": content or ("" if calls else None)}
        if calls:
            msg["tool_calls"] = [calls[i] for i in sorted(calls)]
            for n, c in enumerate(msg["tool_calls"]):
                c["id"] = c["id"] or f"call_{n}"
        if reasoning:
            msg["reasoning_content"] = reasoning
        return {"output": msg, "usage": self.usage(usage), "model": model, "timings": self.timings(timings),
                "status": "incomplete" if finish == "length" else "completed",
                "refusal": {"type": "refusal"} if refused or finish == "content_filter" else None,
                "incomplete_details": {"reason": "length"} if finish == "length" else None}


def get(name: str | None = None) -> Chat:
    """The API a session's config names: Chat Completions, the only one there is. A session made by an older Tenku
    for a cloud API cannot be continued."""
    if name not in (None, "", CHAT):
        raise ValueError(f"this session uses the {name} API, which Tenku no longer supports: it works with local "
                         f"model servers through Chat Completions only. Start a new session.")
    return Chat()


def api_key(env_name: str | None) -> str | None:
    """The key named *env_name*: from the environment, else the one saved under that name with `tenku connect`
    (auth.json)."""
    if not env_name:
        return None
    if os.environ.get(env_name):
        return os.environ[env_name]
    try:
        return _auth.Store().api_keys().get(env_name)
    except Exception:  # noqa: BLE001  (a task container without a home directory: there is nothing saved to find)
        return None

