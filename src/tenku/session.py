"""Sessions on disk, user settings, and the context the first message carries (environment, AGENTS.md).

A session is a runtime directory under $TENKU_HOME/sessions/<id>/ with the runtime's usual layout (prompt.md,
config.json, transcript.json, log/, .state/) plus session.json (cwd, created, mode).
"""
from __future__ import annotations

import contextlib
import json
import os
import platform
import subprocess
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from tenku.runtime import auth
from tenku.runtime.agent import DEFAULT_CONFIG

PROMPT = Path(__file__).resolve().parent / "prompt.md"
DEFAULT_API_BASE = "http://127.0.0.1:8080/v1"          # llama.cpp's own address: what `tenku connect` offers
DEFAULT_KEY_ENV = DEFAULT_CONFIG["api_key_env"]
# Appended to the system prompt in interactive sessions only; headless runs use prompt.md unchanged.
INTERACTIVE_NOTE = ("\nThis is an interactive session with a person. A reply without a tool call ends your turn and is "
                    "shown to them; their next message continues the session.\n")
USER_SETTINGS = ("model", "reasoning_effort", "api_base", "api_key_env", "bash_timeout_s", "request_extra",
                 "shell_environment_policy", "retry_budget_s", "request_max_retries", "stream_max_retries",
                 "unbounded_connection_retries", "stream_idle_timeout_ms",
                 "context_window", "context_management", "max_output_tokens", "model_options")
RETRY_BUDGET_S = None
# Settings that belong to one server: switching servers keeps each one's (connections.py).
SERVER_SETTINGS = ("model", "api_base", "api_key_env", "request_extra", "context_window",
                   "max_output_tokens", "model_options")
PROJECT_FILES = ("AGENTS.md", "CLAUDE.md")     # per directory, the first that exists


def sessions_dir() -> Path:
    return auth.home() / "sessions"


class SettingsError(ValueError):
    """config.json is there but cannot be used; the message says where and why."""


def settings_path() -> Path:
    return auth.home() / "config.json"


def read_settings() -> dict[str, Any]:
    """The person's settings; {} when there is no file. A file that is not a JSON object raises SettingsError, so
    that nothing goes on as if the settings were the defaults (and nothing writes over what is in the file)."""
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read ({exc}).") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg}). Fix it, or "
                            "move the file away to start from the defaults.") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}. Fix it, or move "
                            "the file away to start from the defaults.")
    return data


def load_settings() -> dict[str, Any]:
    """The settings, or {} when the file cannot be used: the command line refuses to start with such a file
    (cli.main), so this only happens when it breaks while a session is open."""
    try:
        return read_settings()
    except SettingsError:
        return {}


@contextlib.contextmanager
def _settings_lock() -> Iterator[None]:
    """Serialize config.json / models.json read-modify-write across concurrent Tenku processes."""
    home = auth.home()
    home.mkdir(parents=True, exist_ok=True)
    with open(home / "config.lock", "a+") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_settings(data: dict[str, Any]) -> None:
    """Through a temporary file, so that an interrupted write leaves the old settings."""
    _atomic_write_json(settings_path(), data)


CONNECTION_SETTINGS = ("reasoning_effort", *SERVER_SETTINGS)


def sync_connection(data: dict[str, Any]) -> None:
    """Keep the active profile in step with older CLI and Advanced settings writers."""
    cid = data.get("active_connection")
    profiles = data.get("connections", {})
    if cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        profiles[cid]["config"] = {k: data[k] for k in CONNECTION_SETTINGS if k in data}


def model_changes(config: dict[str, Any], model: str) -> dict[str, Any]:
    """Only explicitly configured per-model options override connection defaults."""
    options = config.get("model_options") or {}
    local = bool(model_info(model).get("llamacpp"))
    server = {"reasoning_levels": model_info(model).get("reasoning_levels") if local else None,
              "server_progress": True if local else None}
    if not options:
        window = (config.get("model_defaults") or {}).get("context_window")
        return {"context_window": window or context_window(model), **server}
    defaults = config.get("model_defaults") or {}
    changed = {k: defaults.get(k) for k in ("context_window", "max_output_tokens", "request_extra")}
    changed["reasoning_effort"] = defaults.get("reasoning_effort", DEFAULT_CONFIG["reasoning_effort"])
    # a null effort that was picked (none sent) counts; other null options mean "the connection's default"
    changed.update({k: v for k, v in (options.get(model) or {}).items() if v is not None or k == "reasoning_effort"})
    if not changed.get("context_window"):
        changed["context_window"] = context_window(model)
    changed.update(server)
    return changed


def save_setting(key: str, value: Any) -> None:
    """Set one key. Raises SettingsError rather than replace a file it could not read."""
    with _settings_lock():
        data = read_settings()
        data[key] = value
        sync_connection(data)
        write_settings(data)


def save_session_setting(config: dict[str, Any], key: str, value: Any) -> None:
    """A model selected in an older connection must not overwrite a different new-session default."""
    with _settings_lock():
        data = read_settings()
        if not same_connection(config, data):
            return
        data[key] = value
        sync_connection(data)
        write_settings(data)


def same_connection(config: dict[str, Any], data: dict[str, Any]) -> bool:
    """Whether a session with *config* belongs to the connection the settings *data* now have active."""
    if data.get("active_connection") and config.get("connection_id") != data["active_connection"]:
        return False
    from tenku.connections import identity
    return identity(config) == identity(data)


def set_server(extra: dict[str, Any]) -> list[str]:
    """Make the server in *extra* (api_base, api_key_env, model, ...) the one new sessions use. The settings each
    server had before are kept as a profile; the active settings it removed are returned for the notice."""
    from tenku import connections
    with _settings_lock():
        data = read_settings()
        updated, dropped = connections.switch_server(data, extra)
        write_settings(updated)
        return dropped


def setup_problem(cfg: dict[str, Any]) -> str | None:
    """Why a session with this config cannot call a model yet, in words for the person; None when it can. A local
    server needs no key, and one that serves a single model needs no model name either: only its address."""
    if cfg.get("api_base"):
        return None
    return ("No model server is set up yet. Start one (llama.cpp, vLLM, Ollama, ...), then run `tenku connect` to "
            "give its address and pick a model.")


def models_cache() -> dict[str, Any]:
    try:
        data = json.loads((auth.home() / "models.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def refresh_models(token: str, api_base: str, timeout: float = 60) -> list[dict[str, Any]]:
    """Fetch the server's model list (GET /v1/models) with what it says about each model (context windows) and cache
    it in $TENKU_HOME/models.json."""
    data = auth.get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
    listed = [m for m in data.get("data") or [] if isinstance(m, dict)] if isinstance(data, dict) else []
    models = [{"slug": m.get("id"), "display_name": m.get("name") or m.get("display_name"),
               "context_window": m.get("context_window") or m.get("context_length") or m.get("max_model_len")}
              for m in listed]
    for m, raw in zip(models, listed):
        if raw.get("owned_by") == "llamacpp":
            m["llamacpp"] = True
            # its context_length is what the model was trained for, often far more than the server holds
            m["context_window"] = llamacpp_launch_context(raw)
            status = raw.get("status") if isinstance(raw.get("status"), dict) else {}
            m["llamacpp_router"] = bool(status)     # a router lists each model's state; one model, none
            if len(listed) == 1 and not status:              # one model, no router: /props is its own
                found = llamacpp_props(token, api_base)
            elif status.get("value") == "loaded":            # a router's loaded model: asking loads nothing
                found = llamacpp_props(token, api_base, str(m.get("slug") or ""))
            else:
                found = {}
            if m["context_window"] is None:
                m["context_window"] = found.get("context_window")
            if "reasoning_levels" in found:
                m["reasoning_levels"] = found["reasoning_levels"]
    with _settings_lock():
        known = models_cache().get("models") or {}         # one cache for every server: keep the others' entries
        for m in models:
            if not m.get("slug"):
                continue
            prev = known.get(m["slug"]) if isinstance(known.get(m["slug"]), dict) else {}
            merged = {**prev, **{k: m.get(k) for k in ("display_name", "context_window", "llamacpp",
                                                       "llamacpp_router", "reasoning_levels")
                                 if m.get(k) is not None}}
            if m.get("llamacpp") and m.get("context_window") is None:
                merged.pop("context_window", None)      # what was cached before may be the trained size
            known[m["slug"]] = merged
        cache = {"fetched": time.time(), "models": known}
        _atomic_write_json(auth.home() / "models.json", cache)
    return models


def llamacpp_launch_context(entry: dict[str, Any]) -> int | None:
    """The context a llama.cpp router starts a model with, from the launch arguments its model list shows (also
    for a model not loaded yet): --ctx-size, shared by the --parallel slots. None without them (a server that
    serves one model lists none; GET /props answers for it)."""
    status = entry.get("status")
    args = status.get("args") if isinstance(status, dict) else None
    if not isinstance(args, list):
        return None

    def value(*names: str) -> int | None:
        for i, arg in enumerate(args):
            arg = str(arg)
            raw = (args[i + 1] if arg in names and i + 1 < len(args)
                   else arg.split("=", 1)[1] if arg.split("=", 1)[0] in names and "=" in arg else None)
            if raw is not None:
                try:
                    return int(raw)
                except (TypeError, ValueError):
                    return None
        return None

    ctx = value("-c", "--ctx-size")
    if not ctx or ctx <= 0:
        return None
    slots = value("-np", "--parallel") or 1
    return ctx // slots if slots > 1 else ctx


def llamacpp_props(token: str, api_base: str, model: str | None = None) -> dict[str, Any]:
    """What GET /props says about a model a llama.cpp server runs, each only when it says it: context_window, the
    context it runs the model with (its -c, per slot; the model list only has the size the model was trained for),
    and reasoning_levels, the efforts its chat template takes ([] for none). On a router, asking about a model that
    is not loaded loads it."""
    url = api_base.rstrip("/").removesuffix("/v1") + "/props"
    if model:
        url += "?" + urllib.parse.urlencode({"model": model})
    try:
        props = auth.get_json(url, token, timeout=10)
    except Exception:  # noqa: BLE001  (an older server, or a router that cannot load it: nothing learnt)
        return {}
    props = props if isinstance(props, dict) else {}
    found: dict[str, Any] = {}
    settings = props.get("default_generation_settings")
    n_ctx = settings.get("n_ctx") if isinstance(settings, dict) else None
    if isinstance(n_ctx, int) and n_ctx > 0:
        found["context_window"] = n_ctx
    caps = props.get("chat_template_caps")
    if isinstance(caps, dict) and "supports_reasoning_effort" in caps:     # an older server does not say
        levels = caps.get("reasoning_effort_levels") if caps.get("supports_reasoning_effort") else []
        if isinstance(levels, list) and all(isinstance(lv, str) for lv in levels):
            found["reasoning_levels"] = levels
    return found


def learn_llamacpp(token: str, api_base: str, model: str, router: bool) -> dict[str, Any]:
    """Ask a llama.cpp server about *model* (see llamacpp_props) and remember what it said in models.json."""
    found = llamacpp_props(token, api_base, model if router else None)
    if found:
        remember_model(model, found)
    return found


def remember_model(model: str, fields: dict[str, Any]) -> None:
    """Add what was learnt about *model* to models.json, beside what the model lists said."""
    with _settings_lock():
        cache = models_cache()
        known = cache.get("models") if isinstance(cache.get("models"), dict) else {}
        known[model] = {**(known.get(model) if isinstance(known.get(model), dict) else {}), **fields}
        _atomic_write_json(auth.home() / "models.json", {**cache, "models": known})


def saved_api_base() -> str | None:
    """The address of the server new sessions use, if one was set up."""
    base = load_settings().get("api_base")
    return str(base) if base else None


def model_info(model: str) -> dict[str, Any]:
    """What the model lists said about *model* (models.json), or {}."""
    found = (models_cache().get("models") or {}).get(model)
    return found if isinstance(found, dict) else {}


def save_model_effort(config: dict[str, Any], model: str, effort: str | None) -> None:
    """Remember the effort picked for *model* in this connection's model_options, so the next switch to it offers
    it first and new sessions on it start with it. None: none is sent, the server decides."""
    with _settings_lock():
        data = read_settings()
        if not same_connection(config, data):
            return
        options = data.get("model_options") if isinstance(data.get("model_options"), dict) else {}
        entry = options.get(model) if isinstance(options.get(model), dict) else {}
        options[model] = {**entry, "reasoning_effort": effort}
        data["model_options"] = options
        sync_connection(data)
        write_settings(data)


def context_window(model: str) -> int | None:
    """The context the server said it runs *model* with (models.json), or None."""
    return model_info(model).get("context_window")


def new_config(cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """The config.json a session started in *cwd* now would get: the settings, then the overrides."""
    settings = load_settings()
    config: dict[str, Any] = {"model": None, "reasoning_effort": DEFAULT_CONFIG["reasoning_effort"],
                              "workdir": str(cwd), "api_base": None, "api_key_env": DEFAULT_KEY_ENV,
                              "retry_budget_s": RETRY_BUDGET_S}
    config.update({k: v for k, v in settings.items() if k in USER_SETTINGS})
    if interactive:
        config.update(max_turns=None)       # no turn cap: the person can interrupt any time
    config["connection_id"] = settings.get("active_connection") or "current"
    config["model_defaults"] = {k: (overrides or {}).get(k, config.get(k)) for k in
                                ("reasoning_effort", "context_window", "max_output_tokens", "request_extra")}
    model = str((overrides or {}).get("model") or config.get("model") or "")
    config.update(model_changes(config, model))
    config.update(overrides or {})
    config.setdefault("context_window", context_window(str(config["model"])) if config.get("model") else None)
    return config


def create(cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None) -> Path:
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    d = sessions_dir() / sid
    d.mkdir(parents=True)
    prompt = PROMPT.read_text(encoding="utf-8")
    (d / "prompt.md").write_text(prompt + (INTERACTIVE_NOTE if interactive else ""), encoding="utf-8")
    config = new_config(cwd, interactive=interactive, overrides=overrides)
    # Decided once, when the session starts: a folder the person has not said they trust keeps its AGENTS.md and
    # project skills out of the context, wherever the session was started from.
    config.setdefault("project_instructions", trust(cwd) is True)
    (d / "config.json").write_text(json.dumps(config, indent=1) + "\n", encoding="utf-8")
    info = {"id": sid, "cwd": str(cwd), "project": str(cwd),
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "interactive": interactive}
    (d / "session.json").write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
    return d


def info(d: Path) -> dict[str, Any]:
    try:
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        meta = {}
    data["turns"] = meta.get("turn", 0)
    data["updated"] = (d / ".state" / "meta.json").stat().st_mtime if meta else (d / "session.json").stat().st_mtime
    # when the person last sent a message: what lists are ordered by, so a session does not move while it works
    try:
        records = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        data["asked"] = float(records[-1]["time"]) if records else 0.0
        data["has_messages"] = bool(records)
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError):
        data["asked"], data["has_messages"] = 0.0, False
    data["asked"] = data["asked"] or data["updated"]
    data["title"] = data.get("title") or first_user_text(d)
    data["path"] = d
    data["meta"] = meta
    return data


def first_user_text(d: Path) -> str:
    """The person's first words in the session, without the context block that precedes them."""
    try:
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
    except (FileNotFoundError, ValueError, KeyError):
        return ""
    for it in items:
        if it.get("role") == "user":
            content = it.get("content") or []
            # Chat Completions keeps a message without images as a bare string, the other APIs as a list of parts
            text = content if isinstance(content, str) else "".join(
                c.get("text", "") for c in content if isinstance(c, dict))
            return clip_title(text.rsplit("</context>", 1)[-1].strip().splitlines()[0]) if text.strip() else ""
    return ""


def clip_title(line: str, limit: int = 80) -> str:
    """A first line too long to be a title, ended at a word with an ellipsis: cut mid-word, it reads as a fault."""
    if len(line) <= limit:
        return line
    cut = line[:limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:                            # text without spaces (Chinese, a path) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def all_sessions() -> list[dict[str, Any]]:
    """Every session the person has sent a message in, or that has run a model call; the one they wrote to last
    first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir() and (d / "session.json").exists()]
    return sorted((s for s in found if s.get("turns") or s.get("has_messages")), key=lambda s: s["asked"],
                  reverse=True)


def find(prefix: str) -> Path | None:
    root = sessions_dir()
    matches = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(prefix)] if root.is_dir() else []
    return matches[0] if len(matches) == 1 else None


def fork(d: Path, items: list[dict[str, Any]] | None = None, messages: list[dict[str, Any]] | None = None,
         rewind_users: int | None = None) -> Path:
    """A new session in *d*'s folder holding its conversation: the transcript (or *items*, the part of it kept),
    the journal it is shown from (with a rewind of every message from number *rewind_users* on), the message
    records (or *messages*), the images and the file snapshots; titled "… (branch)". *d* is left as it is, and so
    are the files in the folder: both sessions work on them. (/fork in the terminal, `--resume ID --fork`.)"""
    import shutil

    from tenku.runtime.agent import Agent
    if items is None:
        try:
            items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
        except (FileNotFoundError, ValueError, KeyError):
            items = []
    src = info(d)
    new = create(Path(src.get("cwd") or Path.cwd()), interactive=bool(src.get("interactive", True)))
    for name in ("config.json", "prompt.md", "snapshots.json"):
        if (d / name).exists():
            shutil.copy2(d / name, new / name)
    for name in ("images", "snapshots.git"):
        if (d / name).is_dir():
            shutil.copytree(d / name, new / name)
    (new / "log").mkdir(exist_ok=True)
    if (d / "log" / "journal.jsonl").exists():
        shutil.copy2(d / "log" / "journal.jsonl", new / "log" / "journal.jsonl")
    meta = {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    if rewind_users is not None:                    # what came after, taken back as a rewind takes it back
        with open(new / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 3), "turn": meta.get("turn", 0), "kind": "rewind",
                                "users": rewind_users}) + "\n")
    if messages is None:
        try:
            messages = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            messages = []
    (new / "messages.json").write_text(json.dumps(messages, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (new / ".state").mkdir(exist_ok=True)
    meta = {**meta, "status": "idle", "finish_summary": None}
    (new / ".state" / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    copy = Agent(new)                               # writes the transcript with its hash and last good copy
    copy.log_to_stderr = False
    copy.start()
    copy.items = list(items)
    copy.save_transcript()
    copy.save_meta()
    title = src.get("title") or "Untitled"
    set_title(new, title if title.endswith("(branch)") else f"{title} (branch)")
    return new


def trash(d: Path) -> Path:
    """Take a session out of every list by moving it to trash/ under Tenku's home:
    not deleted, so a mistake can be undone by moving it back. Refused while a turn runs in it elsewhere."""
    import fcntl
    import shutil
    lock = d / ".state" / "session.lock"
    if lock.exists():
        with open(lock, "a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("the model is working in that session in another Tenku; stop it there "
                                   "first") from None
            fcntl.flock(f, fcntl.LOCK_UN)
    target = auth.home() / "trash" / d.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{d.name}-{int(time.time())}")
    shutil.move(str(d), str(target))
    return target


def set_title(d: Path, title: str) -> None:
    path = d / "session.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["title"] = title
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def export_markdown(d: Path, max_output_lines: int = 60) -> str:
    """The whole session as Markdown, from its journal: every message, command, output, patch and context edit,
    including what the model later removed from its own context."""
    s = info(d)
    meta = s.get("meta") or {}
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    out = [f"# {s.get('title') or d.name}", "",
           f"Tenku session `{d.name}` · {s.get('cwd')} · {cfg.get('model')} · started {s.get('created')}", ""]
    fence = "````"
    from tenku import export
    known = export._known_calls(d)
    try:
        lines = (d / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        kind = ev.get("kind")
        if kind == "user" and not ev.get("context_only"):
            text = export.user_text(str(ev.get("text", "")))
            out += ["## You" + (" (queued while the model worked)" if ev.get("queued") else ""), "", text, ""]
        elif kind == "user":
            out += ["## You (shared)", "", f"{fence}text", str(ev.get("text", "")), fence, ""]
        elif kind == "assistant" and ev.get("text"):
            out += ["## Model", "", str(ev["text"]), ""]
        elif kind == "tool_call":
            args = export._args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "bash":
                out += [f"{fence}console", f"$ {args.get('command', '')}"]
            elif ev.get("tool") == "apply_patch":
                out += [f"{fence}diff", str(args.get("patch", "")).strip(), fence, ""]
            elif ev.get("tool") == "finish":
                out += [f"**Finished:** {args.get('summary', '')}", ""]
            else:
                out += [f"`{ev.get('tool')}` {json.dumps(args)}", ""]
        elif kind == "tool_result" and ev.get("tool") == "bash":
            text = ""
            try:
                text = Path(str(ev.get("output"))).read_text(encoding="utf-8", errors="replace").split("\n", 1)[-1]
            except (OSError, ValueError):
                pass
            body = text.rstrip("\n").splitlines()
            if len(body) > max_output_lines:
                body = body[: max_output_lines // 2] + [f"… {len(body) - max_output_lines} lines …"] + body[-max_output_lines // 2:]
            status = "killed (timeout)" if ev.get("killed") else f"exit {ev.get('exit_code')}"
            out += [*body, f"[{status}, {ev.get('duration_s')}s]", fence, ""]
        elif kind == "transcript_edit" and ev.get("viewed"):
            from tenku.ui import viewed_note
            out += [f"> ◉ The model viewed {viewed_note(ev['viewed'])}", ""]
        elif kind == "transcript_edit":
            who = "You edited" if ev.get("when") == "between turns" else "The model edited"
            from tenku.ui import edit_note
            note = edit_note({**ev, "before": ev.get("items_before"), "after": ev.get("items_after")})
            out += [f"> ↺ {who} the context: {note}", ""]
        elif kind == "context_managed":
            from tenku.ui import freed_note
            out += [f"> ✂ Tenku freed context: {freed_note(ev)}", ""]
        elif kind == "interrupt":
            out += ["> ⏹ interrupted", ""]
    m = meta
    if m:
        cached = 100 * m.get("cached_tokens", 0) / m["input_tokens"] if m.get("input_tokens") else 0
        out += ["---", "", f"{m.get('model_calls', 0)} model calls · {m.get('tool_calls', 0)} tool calls · input "
                f"{m.get('input_tokens', 0):,} tokens ({cached:.0f}% cached) · output "
                f"{m.get('output_tokens', 0):,}", ""]
    return "\n".join(out)


def for_cwd(cwd: Path, interactive_only: bool = True) -> list[dict[str, Any]]:
    """Sessions started in *cwd* (the interactive ones, unless told otherwise), most recently used first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir()]
    return sorted((s for s in found if s.get("cwd") == str(cwd) and (s.get("turns") or s.get("has_messages"))
                   and (s.get("interactive") or not interactive_only)), key=lambda s: s["asked"], reverse=True)


# ---- context for the first message ------------------------------------------------------------------------------- #
# Git run by Tenku itself in a folder nobody has looked at yet: a repository's own .git/config can name a command
# (core.fsmonitor) that `git ls-files` or `git status` would run, so opening a folder would run code from it.
GIT = ("git", "-c", "core.fsmonitor=false")


def git_root(cwd: Path) -> Path | None:
    try:
        out = subprocess.run([*GIT, "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                             timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def project_key(cwd: Path) -> str:
    """What a trust decision is recorded for: the repository a folder is in, or the folder itself."""
    return str(git_root(cwd.resolve()) or cwd.resolve())


def trust(cwd: Path) -> bool | None:
    """True or False once the person has said whether they trust this folder (`projects` in config.json), else None."""
    projects = load_settings().get("projects")
    level = projects.get(project_key(cwd)) if isinstance(projects, dict) else None
    # a value edited by hand into something else is asked about again, rather than stopping every session
    return {"trusted": True, "untrusted": False}.get(level) if isinstance(level, str) else None


def set_trust(cwd: Path, trusted: bool) -> None:
    with _settings_lock():
        data = read_settings()
        projects = dict(data["projects"]) if isinstance(data.get("projects"), dict) else {}
        projects[project_key(cwd)] = "trusted" if trusted else "untrusted"
        data["projects"] = projects
        write_settings(data)


def project_files(cwd: Path) -> list[Path]:
    """AGENTS.md (or CLAUDE.md) from the repository root down to cwd, outermost first."""
    cwd = cwd.resolve()
    root = git_root(cwd) or cwd
    dirs = [cwd] + [p for p in cwd.parents if root == p or root in p.parents]
    found = []
    for d in reversed(dirs):
        for name in PROJECT_FILES:
            if (d / name).is_file():
                found.append(d / name)
                break
    return found


def environment(cwd: Path) -> str:
    system = platform.system()
    os_name = f"macOS {platform.mac_ver()[0]}" if system == "Darwin" else f"{system} {platform.release()}"
    shell = Path(os.environ.get("SHELL") or "sh").name
    lines = [f"cwd: {cwd}", f"os: {os_name} ({platform.machine()})", f"shell: {shell} (commands run in bash -lc)",
             f"date: {time.strftime('%Y-%m-%d')}"]
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def front_matter(text: str) -> dict[str, str]:
    """The `key: value` lines between the two `---` lines that open a SKILL.md; a value may be quoted, or run over
    indented lines after `>` or `|`. Nothing else of YAML is read: a skill needs its name and description only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            continue
        key, value = name.strip(), value.strip()
        out[key] = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
    return out


def skill_dirs(cwd: Path, project: bool = True) -> list[Path]:
    """Where skills are looked for: the repository's and cwd's `.agents/skills/` and `.tenku/skills/`, and only in a
    folder the person trusts. There are no global skills: a skill describes how to do something in a project, so it
    lives in that project (and what should hold in every session goes in the system prompt, prompt.md)."""
    if not project:
        return []
    dirs: list[Path] = []
    cwd = cwd.resolve()
    for base in dict.fromkeys([git_root(cwd) or cwd, cwd]):
        dirs += [base / ".agents" / "skills", base / ".tenku" / "skills"]
    return dirs


def skills(cwd: Path, project: bool = True) -> list[dict[str, str]]:
    """Skills as the Agent Skills format has them: a directory with a SKILL.md that opens with a name and a
    description. One entry per name; a later directory (the current one's) replaces an earlier one (the root's)."""
    found: dict[str, dict[str, str]] = {}
    for root in skill_dirs(cwd, project):
        for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
            try:
                meta = front_matter(f.read_text(encoding="utf-8", errors="replace")[:8000])
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            found[name] = {"name": name, "description": " ".join((meta.get("description") or "").split())[:500],
                           "path": str(f)}
    return list(found.values())


def context_block(cwd: Path, max_chars: int = 40000, project: bool = True) -> str:
    """Environment and instructions, sent once at the start of a session as part of the first message: the project's
    AGENTS.md files, where the skills are, and which MCP servers there are. *project* is False in a folder the person
    does not trust, whose AGENTS.md and skills are then left out. There are no global instructions files: what
    should hold in every session belongs in the system prompt (src/tenku/prompt.md).
    Nothing is added for what is not there, so a session without these files starts as it always did."""
    parts = [f"<environment>\n{environment(cwd)}\n</environment>"]
    for f, tag in [(f, "project_instructions") for f in (project_files(cwd) if project else [])]:
        text = f.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[truncated; full file: {f}]"
        parts.append(f'<{tag} path="{f}">\n{text.strip()}\n</{tag}>')
    listed = skills(cwd, project)
    if listed:
        rows = "\n".join(f"- {s['name']}: {s['description']} ({s['path']})" for s in listed)
        parts.append("<skills>\nInstructions the person keeps for particular kinds of task, one file each. Read a "
                     f"file when your task matches its description.\n{rows}\n</skills>")
    from tenku import mcp
    names = list(mcp.servers(load_settings()))
    if names:
        parts.append(mcp.note(names, own_command() + " mcp"))
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def own_command() -> str:
    """How a command the model runs reaches this Tenku: `tenku` when that name on PATH is this installation,
    else this interpreter (a source checkout, or a PATH without the installation's directory)."""
    import shlex
    import shutil
    import sys
    found = shutil.which("tenku")
    if found and Path(found).resolve().parent == Path(sys.executable).parent:
        return "tenku"
    return f"{shlex.quote(sys.executable)} -m tenku"
