"""Model providers: how the transcript is sent to an API and how the reply is added back to it.

Each provider keeps the transcript in its own API's native format, so what the model edits in transcript.json is what
is sent. The agent loop only uses this interface:

  image_part                  what an image is called in this API's transcript format (fills {image_part} in the prompt)
  user(parts)                 a user message from Responses-style parts (input_text / input_image)
  note(text)                  a harness note or status line; add_note(agent, text) appends one where the API allows
  tool_result(call_id, text)  the result of one tool call
  digest(resp)                (items to append, tool calls, reply text) from a normalized response
  open_calls(items)           call IDs that have no result yet (after an interrupt)
  pair_calls(items, text)     give every call without a result an error result in place (after a crash); returns count
  strip_images / strip_reasoning(items)   recoveries after the API rejects an image or a reasoning item
  send(agent, token, kind)    one model call; returns the normalized response or raises

A normalized response is a dict with "output" (provider-native output), "usage" in the Responses shape
(input_tokens incl. cached, input_tokens_details.cached_tokens / cache_write_tokens, output_tokens), "status"
("completed" or "incomplete"), "incomplete_details" and "model".

Every provider is Tenku's own code: HTTP goes through httpx2 (net.py), and no vendor SDK is used.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.parse
import uuid
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator

import httpx2

from . import auth as _auth
from . import net
from .calltrace import mark_cache_points

RESPONSES, ANTHROPIC, CHAT = "openai-responses", "anthropic", "openai-chat"


class StreamFailure(Exception):
    """The stream reported a failure (`response.failed` or an `error` event) after the HTTP 200."""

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
    insists on a text/event-stream Content-Type that the ChatGPT route does not send."""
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


def read_stream(lines: Any, listener: Callable[[str, dict[str, Any]], Any] | None = None) -> dict[str, Any]:
    """Assemble a streamed Responses API call into the response object a non-streamed call returns.
    Output items come from `response.output_item.done` (complete items, including encrypted reasoning); the final
    `response.completed` (or `response.incomplete`) supplies status and usage. Anything else is a failure."""
    items: list[tuple[int, dict[str, Any]]] = []
    for event, data in iter_sse(lines):
        if data.strip() == "[DONE]":
            break
        try:
            d = json.loads(data)
        except json.JSONDecodeError:
            continue
        kind = d.get("type") or event or ""
        if listener:
            listener(kind, d)
        if kind == "response.output_item.done" and isinstance(d.get("item"), dict):
            items.append((int(d.get("output_index", len(items))), d["item"]))
        elif kind in ("response.completed", "response.incomplete"):
            final = dict(d.get("response") or {})
            if items:
                final["output"] = [it for _, it in sorted(items, key=lambda p: p[0])]
            return final
        elif kind == "response.failed":
            err = (d.get("response") or {}).get("error") or {}
            raise StreamFailure(err.get("code"), json.dumps({"error": err}))
        elif kind == "error":
            raise StreamFailure(d.get("code") or (d.get("error") or {}).get("code"), data)
    raise StreamInterrupted("the stream ended before response.completed")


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


def _data_url(url: str) -> tuple[str, str] | None:
    """(media type, base64 data) from a data: URL."""
    if not url.startswith("data:") or ";base64," not in url:
        return None
    head, data = url[5:].split(";base64,", 1)
    return head, data


def _text(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    return "".join(p.get("text", "") for p in parts or [] if isinstance(p, dict) and p.get("type") in ("text", "output_text"))


IMAGE_REMOVED = "[harness] an attached image was removed because the API rejected it as invalid image data]"


# ----------------------------------------------------------------------------------------------------------------- #
class Responses:
    """OpenAI Responses API (also the ChatGPT sign-in route). The transcript is the `input` item list."""

    name = RESPONSES
    api_base = "https://api.openai.com/v1"
    api_key_env = "OPENAI_API_KEY"
    image_part = "an input_image part"

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        return {"type": "message", "role": "user", "content": parts}

    def note(self, text: str) -> dict[str, Any]:
        return {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": text}]}

    def add_note(self, agent: Any, text: str) -> None:
        agent.items.append(self.note(text))

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Each output goes after the run of calls and outputs its call belongs to."""
        have = {it.get("call_id") for it in items if it.get("type") == "function_call_output"}
        out: list[dict[str, Any]] = []
        pending: list[Any] = []
        added = 0
        for it in items + [{}]:
            if pending and it.get("type") not in ("function_call", "function_call_output"):
                out += [{"type": "function_call_output", "call_id": c, "output": text} for c in pending]
                added += len(pending)
                pending = []
            if it:
                out.append(it)
            if it.get("type") == "function_call" and it.get("call_id") not in have:
                pending.append(it.get("call_id"))
        items[:] = out
        return added

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"type": "function_call_output", "call_id": call_id, "output": output}

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        kept: list[dict[str, Any]] = []
        text = ""
        for it in resp.get("output") or []:
            t = it.get("type")
            if t == "reasoning":
                if keep_reasoning and it.get("encrypted_content"):
                    kept.append({k: it[k] for k in ("type", "id", "summary", "encrypted_content", "content") if k in it})
            elif t == "message":
                kept.append({"type": "message", "role": it.get("role", "assistant"), "id": it.get("id"),
                             "content": it.get("content", [])})
                text += _text(it.get("content"))
            elif t == "function_call":
                kept.append({k: it[k] for k in ("type", "id", "call_id", "name", "arguments") if k in it})
            else:
                kept.append(it)
        calls = [{"call_id": it.get("call_id"), "name": it.get("name"), "arguments": it.get("arguments") or "{}"}
                 for it in resp.get("output") or [] if it.get("type") == "function_call"]
        return kept, calls, text

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        answered = {i.get("call_id") for i in items if i.get("type") == "function_call_output"}
        return [i.get("call_id") for i in items if i.get("type") == "function_call" and i.get("call_id") not in answered]

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            content = it.get("content")
            if not isinstance(content, list):
                continue
            kept: list[dict[str, Any]] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "input_image":
                    removed += 1
                    kept.append({"type": "input_text", "text": IMAGE_REMOVED})
                else:
                    kept.append(part)
            it["content"] = kept
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        kept = [it for it in items if it.get("type") != "reasoning"]
        removed = len(items) - len(kept)
        items[:] = kept
        return removed

    # Output items go back without their IDs: with store=false nothing refers to them, and an
    # upstream that pools connections rejects an ID minted on another connection
    # ("input item ID does not belong to this connection", 2 of 6 replays of one request, 0 of 6 without IDs).
    UNSENT_ID = ("message", "reasoning", "function_call")

    @staticmethod
    def sendable(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What of the transcript can go out. With store=false a reasoning item verifies only by its encrypted content,
        so one without it (cut off, or written by hand) would fail every later request; it stays in the transcript."""
        return [it for it in items if not (isinstance(it, dict) and it.get("type") == "reasoning"
                                           and not it.get("encrypted_content"))]

    def body(self, agent: Any, plan: bool) -> dict[str, Any]:
        cfg = agent.cfg
        items = [{k: v for k, v in it.items() if k != "id"} if it.get("type") in self.UNSENT_ID and "id" in it else it
                 for it in self.sendable(agent.items)]
        reasoning = {"effort": cfg["reasoning_effort"]} if cfg.get("reasoning_effort") else {}
        body: dict[str, Any] = {
            "model": cfg["model"], "instructions": agent.prompt, "input": items, "tools": agent.tools,
            "parallel_tool_calls": bool(cfg.get("parallel_tool_calls", True)),
            "reasoning": reasoning,
            "store": False, "include": ["reasoning.encrypted_content"],
            "stream": bool(cfg.get("stream", True)) or plan,       # a ChatGPT sign-in requires streaming
        }
        if cfg.get("reasoning_summary"):
            body["reasoning"]["summary"] = cfg["reasoning_summary"]
        if cfg.get("prompt_cache_key", True):
            body["prompt_cache_key"] = agent.meta["session_id"]
        if cfg.get("max_output_tokens") and not plan:            # rejected with a ChatGPT sign-in
            body["max_output_tokens"] = int(cfg["max_output_tokens"])
        return body

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        cfg = agent.cfg
        body = self.body(agent, kind == "chatgpt")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cfg.get("prompt_cache_key", True):
            # Session affinity. Without this header the ChatGPT sign-in route sent each call to a different cache:
            # 0 of 4 calls hit it on a 8K-token prefix; with it, 98% of the prefix was cached (2026-10-11).
            headers["session_id"] = str(uuid.UUID(agent.meta["session_id"]))
        url = str(cfg["api_base"]).rstrip("/") + "/responses"
        agent.sending(body, "input")
        agent._response_started = False
        out = _post(agent, url, headers, body, lambda resp: read_stream(resp, agent._on_stream))
        # read_stream returns only a completed or incomplete response; a service that ignored "stream" (or a JSON
        # route) answers with one object, which must be one too.
        return check_json_reply(out, lambda d: d.get("status") in ("completed", "incomplete")
                                and isinstance(d.get("output", []), list))


def _post(agent: Any, url: str, headers: dict[str, str], body: dict[str, Any], read_stream: Any) -> dict[str, Any]:
    """POST a JSON body; read a stream when one was asked for (the ChatGPT route sends no Content-Type), else JSON."""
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


def _chat_target(api_base: Any, model: Any) -> tuple[str, str, str]:
    host = (urllib.parse.urlparse(str(api_base or "")).hostname or "").lower()
    raw = str(model or "").lower()
    slug = raw.rsplit("/", 1)[-1].split("@", 1)[0]
    return host, raw, slug


def _chat_sends_reasoning(setting: Any, host: str, slug: str, items: list[dict[str, Any]]) -> tuple[bool, bool]:
    """(send_reasoning, fill_empty_on_tool_calls). DeepSeek, Kimi, GLM, MiniMax and Qwen models expect earlier
    `reasoning_content` back during tool-call turns (DeepSeek and Kimi reject a missing field with HTTP 400), wherever
    they are served (OpenRouter, a local server); OpenRouter verifies `reasoning_details`. Other compatible servers
    often reject unknown fields on assistant messages."""
    interleaved = (bool(_INTERLEAVED_RE.match(slug))
                   or any(isinstance(i, dict) and i.get("reasoning_details") for i in items))
    fill_empty = bool(re.match(r"^(?:deepseek-(?:reasoner|r\d|v[4-9])|kimi-k[2-9]|glm-)", slug))
    if setting in (True, "on", "true", "always"):
        return True, fill_empty
    if setting in (False, "off", "false", "never"):
        return False, False
    return interleaved or "openrouter.ai" in host, fill_empty


def _json_object(raw: Any) -> bool:
    if raw in (None, ""):
        return True                         # sent as {}
    try:
        return isinstance(json.loads(raw) if isinstance(raw, str) else raw, dict)
    except (TypeError, ValueError):
        return False


def _chat_effort(effort: Any, host: str, slug: str, levels: Any = None) -> dict[str, Any]:
    """The effort in the service's field names, levels unchanged: OpenRouter's `reasoning`, else `reasoning_effort`
    for the models that take it. *levels* is what the model's server listed (llama.cpp's /props): then those, and
    only those, are sent, whatever the model is called. `request_extra` overrides these fields."""
    if not effort:
        return {}
    eff = str(effort)
    if isinstance(levels, list):
        return {"reasoning_effort": eff} if eff in levels else {}
    off = eff in ("none", "off")
    if "openrouter.ai" in host:
        return {"reasoning": {"effort": "none" if off else eff}}
    if ("generativelanguage.googleapis.com" in host or slug.startswith(("gemini-2.5", "gemini-3", "gemini-4",
                                                                         "o1", "o3", "o4", "gpt-5", "gpt-6",
                                                                         "qwen3", "qwen4"))):
        if off and "generativelanguage.googleapis.com" in host:
            return {}
        return {"reasoning_effort": eff}
    return {}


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


def _merge_stream_list(acc: list[dict[str, Any]], incoming: Any) -> None:
    """Accumulate streamed indexed dicts (such as OpenRouter `reasoning_details`)."""
    if not isinstance(incoming, list):
        return
    for item in incoming:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, int) and 0 <= idx < len(acc) and acc[idx].get("type") == item.get("type"):
            cur = acc[idx]
            for k, v in item.items():
                if k in ("text", "summary", "data", "signature") and isinstance(v, str):
                    cur[k] = str(cur.get(k) or "") + v
                elif v is not None:
                    cur[k] = v
        else:
            acc.append(dict(item))


def _chat_mark_anthropic_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenRouter forwards Anthropic `cache_control` breakpoints on `anthropic/*` models."""
    out = [dict(m) for m in messages]
    targets = [0] + ([len(out) - 1] if len(out) > 1 else [])
    for idx in targets:
        c = out[idx].get("content")
        if isinstance(c, str) and c:
            out[idx] = {**out[idx], "content": [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]}
        elif isinstance(c, list) and c and isinstance(c[-1], dict) and "cache_control" not in c[-1]:
            blocks = list(c)
            blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
            out[idx] = {**out[idx], "content": blocks}
    return out


class Chat:
    """OpenAI-compatible Chat Completions (OpenRouter, Gemini, llama.cpp, vLLM, Ollama, ...). The transcript
    is the `messages` list without the system message, which comes from prompt.md."""

    name = CHAT
    api_base = ""                 # no default: set api_base for the service you use
    api_key_env = "OPENAI_API_KEY"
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
            for k in ("reasoning_content", "reasoning", "reasoning_details"):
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
            for key in ("reasoning_content", "reasoning", "reasoning_details"):
                if key in it:
                    del it[key]
                    removed += 1
        return removed

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in specs]

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        host, raw, slug = _chat_target(cfg.get("api_base"), cfg.get("model"))
        send_reasoning, fill_empty = _chat_sends_reasoning(cfg.get("send_reasoning", "auto"), host, slug, agent.items)
        mistral = slug.startswith(_MISTRAL_MODELS)     # Mistral's templates take 9-character tool call IDs
        id_map: dict[str, str] = {}
        messages: list[dict[str, Any]] = [{"role": "system", "content": agent.prompt}]
        for it in agent.items:
            role = it.get("role")
            if role == "assistant":
                m = dict(it) if send_reasoning else {
                    k: v for k, v in it.items() if k not in ("reasoning_content", "reasoning", "reasoning_details")}
                has_reasoning = bool(m.get("reasoning_content") or m.get("reasoning") or m.get("reasoning_details"))
                if not m.get("content") and not m.get("tool_calls") and not (send_reasoning and has_reasoning):
                    continue                # nothing to send (a cut-off reply); most APIs reject it
                if m.get("content") is None:
                    m["content"] = ""       # several OpenAI-compatible gateways reject null assistant content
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
        if "openrouter.ai" in host and ("anthropic/" in raw or slug.startswith("claude-")):
            messages = _chat_mark_anthropic_cache(messages)
        stream = bool(cfg.get("stream", True))
        body: dict[str, Any] = {"model": cfg["model"], "messages": messages,
                                "tools": self.tools(agent.tools), "stream": stream}
        if stream and not getattr(agent, "_no_stream_options", False):
            body["stream_options"] = {"include_usage": True}
        if stream and cfg.get("server_progress"):
            body["return_progress"] = True                    # llama.cpp: chunks while it reads the prompt
        if cfg.get("max_output_tokens"):
            key = "max_completion_tokens" if slug.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")) else "max_tokens"
            body[key] = int(cfg["max_output_tokens"])
        body.update(_chat_effort(cfg.get("reasoning_effort"), host, slug, cfg.get("reasoning_levels")))
        body.update(cfg.get("request_extra") or {})            # explicit user fields always win
        return body

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        if not agent.cfg.get("api_base"):
            raise HTTPStatusError(400, json.dumps({"error": {"message": "openai-chat needs api_base, e.g. "
                                                             "https://openrouter.ai/api/v1"}}))
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if "openrouter.ai" in (urllib.parse.urlparse(str(agent.cfg["api_base"])).hostname or "").lower():
            headers["x-session-id"] = str(uuid.UUID(agent.meta["session_id"]))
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
        if msg.get("reasoning_details"):
            out["reasoning_details"] = msg["reasoning_details"]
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
        if isinstance(u.get("cost"), (int, float)):
            out["cost_usd"] = float(u["cost"])
        return out

    def read_stream(self, lines: Any, agent: Any) -> dict[str, Any]:
        content, reasoning, model, finish = "", "", None, None
        reasoning_details: list[dict[str, Any]] = []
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
                if delta.get("reasoning_details"):
                    _merge_stream_list(reasoning_details, delta["reasoning_details"])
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
                    # Keep vendor tool-call fields (e.g. Gemini 2.5/3 `extra_content.google.thought_signature`).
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
        if reasoning_details:
            msg["reasoning_details"] = reasoning_details
        return {"output": msg, "usage": self.usage(usage), "model": model, "timings": self.timings(timings),
                "status": "incomplete" if finish == "length" else "completed",
                "refusal": {"type": "refusal"} if refused or finish == "content_filter" else None,
                "incomplete_details": {"reason": "length"} if finish == "length" else None}

# ----------------------------------------------------------------------------------------------------------------- #
# Claude: adaptive thinking without block_binding (thinking blocks are kept with their signatures, and an edited
# transcript keeps them as it keeps reasoning items on GPT), the model's maximum output, harness notes as
# mid-conversation system messages, and prompt-cache breakpoints where the last requests ended. A response that a
# safety classifier stops ends the turn (agent.handle_refusal); it is never retried on another model.
MAX_TOKENS = 128000                    # max_output_tokens null = the model's maximum
CACHE_BREAKPOINTS = 4                  # the API's limit per request, the top-level automatic breakpoint included
# Models that take mid-conversation system messages; the others get harness notes as user text.
SYSTEM_MESSAGES = ("claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-sonnet-5-5", "claude-haiku-5-5",
                   "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5", "claude-mythos")


def claude_name(model: Any) -> str:
    """The Claude model name inside a prefixed one (anthropic/claude-opus-5-5 -> claude-opus-5-5)."""
    name = str(model or "")
    i = name.find("claude-")
    return name[i:] if i >= 0 else name


def takes_system(model: str) -> bool:
    name = claude_name(model).lower()
    return name.startswith(SYSTEM_MESSAGES) or bool(
        re.match(r"^claude-(?:opus|sonnet|haiku|fable)-(?:[6-9]|\d{2,})", name)
    )


NO_ADAPTIVE_THINKING = ("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4-0",
                        "claude-sonnet-4-0", "claude-3")


ANTHROPIC_VERSION = "2023-06-01"


def anthropic_headers(api_key: str) -> dict[str, str]:
    return {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}


def anthropic_models(api_key: str, base_url: str, timeout: float = 60) -> list[dict[str, Any]]:
    """Every model the Messages API lists (GET /v1/models, page by page)."""
    url, models, after = str(base_url).rstrip("/") + "/v1/models", [], None
    with net.client(url, timeout) as http:
        while True:
            try:
                resp = http.get(url, params={"limit": 1000, **({"after_id": after} if after else {})},
                                headers=anthropic_headers(api_key))
            except httpx2.TransportError as exc:
                raise net.translate(exc) from None
            if resp.status_code >= 400:
                raise HTTPStatusError(resp.status_code, resp.text, _retry_after(resp.headers))
            page = resp.json()
            models += [m for m in page.get("data") or [] if isinstance(m, dict)]
            after = page.get("last_id")
            if not page.get("has_more") or not after:
                return models


class Anthropic:
    """Claude through the Messages API: one POST to /v1/messages, its answer streamed as server-sent events and put
    together here (read_stream). The transcript is the `messages` list (assistant turns are kept exactly as returned,
    thinking blocks and signatures included)."""

    name = ANTHROPIC
    api_base = "https://api.anthropic.com"
    api_key_env = "ANTHROPIC_API_KEY"
    image_part = "an image block"

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        content = []
        for p in parts:
            if p.get("type") == "input_image" and _data_url(str(p.get("image_url", ""))):
                media, data = _data_url(str(p["image_url"]))  # type: ignore[misc]
                content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            else:
                content.append({"type": "text", "text": p.get("text", "")})
        return {"role": "user", "content": content}

    def note(self, text: str) -> dict[str, Any]:
        # A text block after the tool results, earlier copies left in place: append-only, so later thinking stays valid.
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    def add_note(self, agent: Any, text: str) -> None:
        """A mid-conversation system message where the model takes one: only after a user message (one right after a
        system message is merged into it). Anywhere else the note is user text."""
        items = agent.items
        last = items[-1] if items else {}
        system = takes_system(agent.cfg["model"])
        if system and last.get("role") == "system" and isinstance(last.get("content"), str):
            last["content"] += "\n" + text
        elif system and last.get("role") == "user":
            items.append({"role": "system", "content": text})
        else:
            items.append(self.note(text))

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Missing results go in a user message right after their assistant message (the API merges it with the user
        message that follows, so the tool_result blocks come first, as they must)."""
        missing = set(self.open_calls(items))
        added = 0
        i = 0
        while i < len(items):
            content = items[i].get("content")
            ids = [b.get("id") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"] \
                if items[i].get("role") == "assistant" and isinstance(content, list) else []
            blocks = [{"type": "tool_result", "tool_use_id": t, "content": text, "is_error": True}
                      for t in ids if t in missing]
            if blocks:
                items.insert(i + 1, {"role": "user", "content": blocks})
                added += len(blocks)
                i += 1
            i += 1
        return added

    @staticmethod
    def cache_points(ends: list[int], messages: list[dict[str, Any]]) -> list[int]:
        """Messages that get an explicit prompt-cache breakpoint: where each of the last three requests ended.

        The top-level automatic breakpoint caches every request whole, but a read only finds an entry written at an
        earlier breakpoint within about 20 blocks. When the transcript is edited near its end (the model swapping images
        in and out through transcript.json), the last request's entry no longer matches and the edit is usually
        further back than that, so the whole prefix would be written again at the cache-write price. A breakpoint
        where each earlier request ended leaves an entry from before the edit. Breakpoints already in the transcript
        count against the API's limit."""
        def cacheable(m: dict[str, Any]) -> bool:
            c = m.get("content")
            if m.get("role") not in ("user", "assistant") or not isinstance(c, list) or not c:
                return False
            last = c[-1]
            return (isinstance(last, dict) and last.get("type") not in ("thinking", "redacted_thinking")
                    and not (last.get("type") == "text" and not last.get("text")) and "cache_control" not in last)
        used = sum(1 for m in messages if isinstance(m.get("content"), list)
                   for b in m["content"] if isinstance(b, dict) and "cache_control" in b)
        points: list[int] = []
        for end in sorted(set(ends), reverse=True):
            if len(points) >= CACHE_BREAKPOINTS - 1 - used:
                break
            i = min(end - 1, len(messages) - 2)       # the final message has the automatic breakpoint
            while i >= 0 and not cacheable(messages[i]):
                i -= 1
            if i >= 0 and i not in points:
                points.append(i)
        return sorted(points)

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "content": output}]}

    @staticmethod
    def clean_block(block: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in block.items() if v is not None}

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        blocks = [self.clean_block(b) for b in resp.get("output") or []
                  if keep_reasoning or b.get("type") not in ("thinking", "redacted_thinking")]
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        calls = []
        cut = resp.get("stop_reason") in ("max_tokens", "refusal")
        for b in blocks:
            if b.get("type") == "tool_use":
                calls.append({"call_id": b.get("id"), "name": b.get("name"), "arguments": json.dumps(b.get("input")),
                              "invalid": "the response was cut off before this call was complete; it was not run"
                              if cut else None})
        return ([{"role": "assistant", "content": blocks}] if blocks else []), calls, text

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        answered = {b.get("tool_use_id") for i in items if i.get("role") == "user" and isinstance(i.get("content"), list)
                    for b in i["content"] if isinstance(b, dict) and b.get("type") == "tool_result"}
        return [b.get("id") for i in items if i.get("role") == "assistant" and isinstance(i.get("content"), list)
                for b in i["content"] if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") not in answered]

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0

        def clean(content: list[Any]) -> list[Any]:
            nonlocal removed
            out = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "image":
                    removed += 1
                    out.append({"type": "text", "text": IMAGE_REMOVED})
                elif isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                    out.append({**b, "content": clean(b["content"])})
                else:
                    out.append(b)
            return out

        for it in items:
            if isinstance(it.get("content"), list):
                it["content"] = clean(it["content"])
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if it.get("role") == "assistant" and isinstance(it.get("content"), list):
                kept = [b for b in it["content"] if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
                removed += len(it["content"]) - len(kept)
                it["content"] = kept
        return removed

    @staticmethod
    def sendable(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What of the transcript can go out; the transcript itself keeps everything. The API rejects a thinking block
        without its signature (a reply cut off mid-thinking), redacted thinking without data and an empty text block,
        and a message left with no content; any of them would fail every later request of the session."""
        def ok(b: Any) -> bool:
            if not isinstance(b, dict):
                return True
            kind = b.get("type")
            if kind == "thinking":
                return bool(b.get("signature"))
            if kind == "redacted_thinking":
                return bool(b.get("data"))
            if kind == "text":
                return bool(b.get("text"))
            return True
        out = []
        for m in items:
            c = m.get("content")
            if isinstance(c, list):
                kept = [b for b in c if ok(b)]
                if not kept:
                    continue
                m = m if len(kept) == len(c) else {**m, "content": kept}
            elif not c:
                continue
            out.append(m)
        return out

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Streamed requests: tool inputs (patches can be long) stream as generated; they are validated before running.
        return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"],
                 "eager_input_streaming": True} for t in specs]

    def params(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        model = cfg["model"]
        old = claude_name(model).startswith(NO_ADAPTIVE_THINKING)
        max_tokens = int(cfg.get("max_output_tokens") or (64000 if old else MAX_TOKENS))
        messages = self.sendable(agent.items)
        system = takes_system(model)
        # A system message must precede an assistant message or end the list. One that does not (the person's next
        # message, or an item the model appended to its transcript, follows it), and every one on a model that takes
        # none, goes as user text on the wire; the transcript keeps it as it is.
        messages = [dict(m, role="user") if m.get("role") == "system" and not (
            system and (i + 1 == len(messages) or messages[i + 1].get("role") == "assistant")) else m
            for i, m in enumerate(messages)]
        params: dict[str, Any] = {
            "model": model, "max_tokens": max_tokens, "system": agent.prompt, "messages": messages,
            "tools": self.tools(agent.tools), "cache_control": {"type": "ephemeral"},
        }
        if not old:
            thinking: dict[str, Any] = {"type": "adaptive"}
            if cfg.get("reasoning_summary"):
                thinking["display"] = "summarized"
            params["thinking"] = thinking
            if cfg.get("reasoning_effort"):                  # none chosen: the API's own default
                params["output_config"] = {"effort": str(cfg["reasoning_effort"])}
        if not cfg.get("parallel_tool_calls", True):
            params["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        return params

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        if not token:
            raise HTTPStatusError(401, json.dumps({"error": {"type": "authentication_error", "message":
                                                             f"set {agent.cfg.get('api_key_env') or self.api_key_env}"}}))
        params = self.params(agent)
        points = self.cache_points(agent.request_ends, params["messages"])
        agent.sending(params, "messages", points)
        wire = {**params, "messages": mark_cache_points(params["messages"], points)} if points else params
        # ?beta=true: the route Anthropic's SDK uses for these parameters (adaptive thinking, output_config, ...).
        url = str(agent.cfg.get("api_base") or self.api_base).rstrip("/") + "/v1/messages?beta=true"
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream", **anthropic_headers(token)}
        data = _post(agent, url, headers, {**wire, "stream": True}, lambda lines: self.read_stream(lines, agent))
        # A service that ignored "stream" answers with the whole message as JSON, which has the same shape.
        data = check_json_reply(data, lambda d: isinstance(d.get("content"), list))
        if not data.get("stop_reason"):
            # A stream cut before message_delta/message_stop (a dropped connection, a proxy that closes cleanly on an
            # upstream failure) leaves a message with no stop reason, often a thinking block without its signature.
            # It is not a reply; retry rather than keep it.
            agent._check_cancel()
            raise StreamInterrupted("the stream ended before message_stop (no stop_reason)")
        agent.request_ends = (agent.request_ends + [len(params["messages"])])[-3:]
        u = data.get("usage") or {}
        read, written = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
        stop = data.get("stop_reason")
        details = {"reason": stop, **({"stop_details": data["stop_details"]} if data.get("stop_details") else {})}
        return {"output": data.get("content") or [], "model": data.get("model"), "stop_reason": stop,
                "status": "incomplete" if stop in ("max_tokens", "model_context_window_exceeded") else "completed",
                "incomplete_details": details if stop in ("max_tokens", "refusal", "model_context_window_exceeded")
                else None,
                "refusal": (data.get("stop_details") or {"type": "refusal"}) if stop == "refusal" else None,
                "input_transformations": data.get("input_transformations"),
                "usage": {"input_tokens": int(u.get("input_tokens") or 0) + read + written,
                          "input_tokens_details": {"cached_tokens": read, "cache_write_tokens": written},
                          "output_tokens": int(u.get("output_tokens") or 0),
                          "output_tokens_details": {"reasoning_tokens": 0}}}

    def read_stream(self, lines: Any, agent: Any) -> dict[str, Any]:
        """Put a streamed message together the way the API would have returned it whole: `message_start` gives the
        message, each content block starts whole and grows by its deltas, `message_delta` gives the stop reason and
        the final usage (cumulative counts: they replace, not add). Events are passed on to the display as they come."""
        msg: dict[str, Any] | None = None
        blocks: dict[int, dict[str, Any]] = {}
        partial_json: dict[int, str] = {}
        for _event, raw in iter_sse(lines):
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            kind = str(d.get("type") or _event or "")
            if kind == "error":
                err = d.get("error") if isinstance(d.get("error"), dict) else {"message": str(d.get("error"))}
                raise StreamFailure(err.get("type"), json.dumps({"error": err}))
            if kind == "message_start":
                msg = dict(d.get("message") or {})
                msg["usage"] = dict(msg.get("usage") or {})
                blocks = {i: dict(b) for i, b in enumerate(msg.get("content") or [])}
            elif msg is None:
                continue                                  # a ping, before the message
            elif kind == "content_block_start":
                i, block = int(d.get("index", len(blocks))), dict(d.get("content_block") or {})
                blocks[i] = block
                if block.get("type") == "fallback" and isinstance(block.get("to"), dict):
                    msg["model"] = block["to"].get("model", msg.get("model"))   # the model that served the reply
            elif kind == "content_block_delta":
                i, delta = int(d.get("index", 0)), d.get("delta") or {}
                block = blocks.setdefault(i, {})
                t = delta.get("type")
                if t == "text_delta":
                    block["text"] = block.get("text", "") + delta.get("text", "")
                elif t == "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                elif t == "signature_delta":
                    block["signature"] = delta.get("signature", "")
                elif t == "input_json_delta":
                    partial_json[i] = partial_json.get(i, "") + delta.get("partial_json", "")
                elif t == "citations_delta":
                    block["citations"] = [*(block.get("citations") or []), delta.get("citation")]
                elif t == "compaction_delta":
                    block["content"], block["encrypted_content"] = delta.get("content"), delta.get("encrypted_content")
            elif kind == "content_block_stop":
                i = int(d.get("index", 0))
                if partial_json.get(i):
                    try:
                        blocks.setdefault(i, {})["input"] = json.loads(partial_json.pop(i))
                    except ValueError:
                        raise StreamInterrupted("a tool call's arguments arrived as incomplete JSON") from None
            elif kind == "message_delta":
                delta = d.get("delta") or {}
                for key in ("stop_reason", "stop_sequence", "stop_details"):
                    msg[key] = delta.get(key)
                for key in ("container", "context_management", "input_transformations"):
                    value = delta.get(key) if key == "container" else d.get(key, delta.get(key))
                    if value is not None:
                        msg[key] = value
                msg["usage"].update({k: v for k, v in (d.get("usage") or {}).items() if v is not None})
            self.relay(agent, kind, d, {i: str(b.get("type")) for i, b in blocks.items()})
        if msg is None:
            raise StreamInterrupted("the stream ended before message_start")
        msg["content"] = [blocks[i] for i in sorted(blocks)]
        return msg

    @staticmethod
    def relay(agent: Any, kind: str, d: dict[str, Any], kinds: dict[int, str]) -> None:
        """Pass streamed events on in the Responses event names the display understands."""
        if kind == "content_block_start":
            if (d.get("content_block") or {}).get("type") == "thinking":
                agent._on_stream("response.reasoning_summary_part.added", {})
        elif kind == "content_block_delta":
            delta = d.get("delta") or {}
            if delta.get("type") == "text_delta":
                agent._on_stream("response.output_text.delta", {"delta": delta.get("text", "")})
            elif delta.get("type") == "thinking_delta":
                agent._on_stream("response.reasoning_summary_text.delta", {"delta": delta.get("thinking", "")})
            else:
                agent._check_cancel()
        elif kind == "content_block_stop":
            agent._on_stream("response.reasoning_summary_part.done" if kinds.get(int(d.get("index", 0))) == "thinking"
                             else "response.output_item.done", {})
        elif kind == "message_stop":
            agent._on_stream("response.completed", {})
        else:
            agent._check_cancel()


PROVIDERS = {RESPONSES: Responses, CHAT: Chat, ANTHROPIC: Anthropic}


def get(name: str | None) -> Any:
    try:
        return PROVIDERS[name or RESPONSES]()
    except KeyError:
        raise ValueError(f"unknown provider {name!r}; choose one of {', '.join(PROVIDERS)}") from None


def api_key(env_name: str | None) -> str | None:
    """The key named *env_name*: from the environment, else the one saved under that name with `tenku login
    <provider>` (auth.json)."""
    if not env_name:
        return None
    if os.environ.get(env_name):
        return os.environ[env_name]
    try:
        return _auth.Store().api_keys().get(env_name)
    except Exception:  # noqa: BLE001  (a task container without a home directory: there is nothing saved to find)
        return None

