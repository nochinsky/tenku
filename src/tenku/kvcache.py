"""A llama.cpp server's prompt cache, kept for a session across Tenku restarts.

The server holds the conversation's processed tokens (its KV cache) in a slot, and loses them when Tenku quits and
another conversation takes the slot, or when the server restarts. Resuming a long session then means the server
reads all of it again: minutes, for a large context on local hardware. llama.cpp can write a slot to a file and read
it back (`POST /slots/<id>?action=save|restore`, with the server started with `--slot-save-path DIR`), so when an
interactive session ends, its slot is saved, and when it is resumed, the slot is restored before the first call.

Only for a server that runs one model in one slot (`--parallel 1`): with several slots there is no telling which
one served the session, and a router's slots belong to the models it loads. A cache file holds every token of the
context and can take gigabytes, and the files are on the server, where Tenku cannot delete them; so there are only
a few, `tenku-1.bin` to `tenku-N.bin` (N = `llamacpp_cache_files` in ~/.tenku/config.json, 3 by default, 0 turns
this off), each given to the session that saved it most recently. ~/.tenku/server-caches.json says which session's
cache is in which file, for which model. A file restored into the wrong conversation does no harm: the server reuses
only the tokens a request starts with, and reads the rest.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from tenku import session
from tenku.runtime import auth, providers

DEFAULT_FILES = 3
TIMEOUT_S = 600.0          # writing or reading gigabytes takes a while


def registry_path() -> Path:
    return auth.home() / "server-caches.json"


def _registry() -> dict[str, list[dict[str, Any]]]:
    try:
        data = json.loads(registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: [e for e in v if isinstance(e, dict)] for k, v in data.items() if isinstance(v, list)} \
        if isinstance(data, dict) else {}


def file_limit() -> int:
    value = session.load_settings().get("llamacpp_cache_files", DEFAULT_FILES)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else DEFAULT_FILES


def server_of(cfg: dict[str, Any]) -> tuple[str, str] | None:
    """The key and base URL of the session's llama.cpp server, or None when it is not one whose cache is kept."""
    if cfg.get("provider") != providers.CHAT or not cfg.get("api_base"):
        return None
    info = session.model_info(str(cfg.get("model") or ""))
    if not info.get("llamacpp") or info.get("llamacpp_router"):
        return None
    key = providers.api_key(str(cfg.get("api_key_env") or "")) or ""
    return key, str(cfg["api_base"]).rstrip("/").removesuffix("/v1")


def _model(key: str, base: str) -> dict[str, Any] | None:
    """What identifies the cache the server holds: its model file and context. None when it has more than one slot,
    or does not say."""
    props = auth.get_json(base + "/props", key, timeout=10)
    if not isinstance(props, dict) or props.get("total_slots") != 1 or not props.get("model_path"):
        return None
    n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx")
    return {"model_path": str(props["model_path"]), "n_ctx": n_ctx}


def _file_for(entries: list[dict[str, Any]], session_id: str, limit: int) -> str:
    """The session's own file, else a free one, else the one saved longest ago. Files beyond *limit* (it was
    lowered) are not used again."""
    names = [f"tenku-{k}.bin" for k in range(1, limit + 1)]
    entries = [e for e in entries if e.get("file") in names]
    for e in entries:
        if e.get("session") == session_id:
            return str(e["file"])
    taken = {e.get("file") for e in entries}
    for name in names:
        if name not in taken:
            return name
    return str(min(entries, key=lambda e: e.get("saved") or 0)["file"])


def save(cfg: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Write the server's slot to a file for *session_id*: {"tokens", "seconds", "file"}, or None when the server
    is not one whose cache is kept. Raises what the server answered when it refused (auth.HTTPError: 501 when it
    was started without --slot-save-path) or could not be reached."""
    limit = file_limit()
    server = server_of(cfg) if limit else None
    if server is None:
        return None
    key, base = server
    model = _model(key, base)
    if model is None:
        return None
    with session._settings_lock():
        name = _file_for(_registry().get(base, []), session_id, limit)
    answer = auth.post_json(base + "/slots/0?action=save", {"filename": name}, key, timeout=TIMEOUT_S)
    tokens = int(answer.get("n_saved") or 0) if isinstance(answer, dict) else 0
    with session._settings_lock():
        reg = _registry()
        kept = [e for e in reg.get(base, []) if e.get("file") != name and e.get("session") != session_id]
        reg[base] = kept + [{"file": name, "session": session_id, "tokens": tokens, "saved": time.time(), **model}]
        session._atomic_write_json(registry_path(), reg)
    seconds = ((answer.get("timings") or {}).get("save_ms") or 0) / 1000 if isinstance(answer, dict) else 0
    return {"tokens": tokens, "seconds": seconds, "file": name}


def restore(cfg: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Read *session_id*'s saved slot back into the server: {"tokens", "seconds", "file"}, or None when there is
    none for this server and the model it runs now (another model file or context makes a saved cache useless).
    Raises as save() does."""
    server = server_of(cfg) if file_limit() else None
    if server is None:
        return None
    key, base = server
    entry = next((e for e in _registry().get(base, []) if e.get("session") == session_id), None)
    if entry is None:
        return None
    model = _model(key, base)
    if model is None or model["model_path"] != entry.get("model_path") or model["n_ctx"] != entry.get("n_ctx"):
        return None
    answer = auth.post_json(base + "/slots/0?action=restore", {"filename": entry["file"]}, key, timeout=TIMEOUT_S)
    if not isinstance(answer, dict):
        return None
    return {"tokens": int(answer.get("n_restored") or 0),
            "seconds": ((answer.get("timings") or {}).get("restore_ms") or 0) / 1000, "file": entry["file"]}
