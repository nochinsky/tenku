"""Named, human-managed model connections. Flat settings remain the active connection for CLI compatibility."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid
from urllib.parse import urlsplit

from freehand import session
from freehand.runtime import auth, providers


class ConnectionSettingsError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def require(condition: Any, message: str, status: int = 400) -> None:
    if not condition:
        raise ConnectionSettingsError(message, status)


def endpoint(value: Any) -> str:
    require(isinstance(value, str), "An endpoint must be a URL.")
    try:
        parsed = urlsplit(value)
        require(parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment,
                "Use an http(s) endpoint without credentials, query parameters or fragments.")
        require(parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
                "Remote endpoints must use HTTPS. HTTP is allowed only on loopback.")
    except ValueError:
        raise ConnectionSettingsError("Invalid endpoint URL.") from None
    return value.rstrip("/")


def validate_advanced(values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if key == "compaction":
            from freehand.runtime.compaction import validate
            validate(value)
        elif key == "api_base":
            endpoint(value)
        elif key == "gateway":
            require(isinstance(value, dict)
                    and set(value) <= {"api_base", "api_key_env", "accounts", "anthropic_api_base"},
                    "Gateway uses api_base, api_key_env, accounts and optional anthropic_api_base.")
            endpoint(value.get("api_base"))
            if "anthropic_api_base" in value:
                endpoint(value["anthropic_api_base"])
            accounts = value.get("accounts", {})
            require(isinstance(accounts, dict) and len(accounts) <= 100
                    and all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()),
                    "Gateway accounts must map model prefixes to account names.")
            key_env = value.get("api_key_env", "OPENAI_API_KEY")
            require(isinstance(key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env),
                    "Choose the environment variable containing the gateway key.")
        elif key == "provider":
            from freehand.runtime import providers
            require(value in (providers.RESPONSES, providers.CHAT, providers.ANTHROPIC), "Unknown provider.")
        elif key == "auth":
            require(value in ("auto", "chatgpt", "api_key", "none"), "Unknown authentication method.")
        elif key == "api_key_env":
            require(isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value),
                    "Choose the environment variable containing the API key.")
        elif key in ("context_window", "max_output_tokens"):
            require(type(value) is int and 1 <= value <= 100_000_000, f"Invalid {key} token limit.")
        elif key == "model_options":
            require(isinstance(value, dict) and len(value) <= 200, "Model options must be an object of model IDs.")
            allowed = {"context_window", "max_output_tokens", "reasoning_effort", "request_extra"}
            for model, options in value.items():
                require(isinstance(model, str) and 0 < len(model) <= 1000 and isinstance(options, dict)
                        and set(options) <= allowed, "Invalid model options.")
                validate_advanced(options)
        elif key in ("request_extra", "shell_environment_policy"):
            require(isinstance(value, dict), f"{key} must be a JSON object.")
        elif key in ("bash_timeout_s", "retry_budget_s"):
            require(type(value) in (int, float) and 1 <= value <= 86400, f"{key} must be 1–86400 seconds.")
        elif key in ("request_max_retries", "stream_max_retries"):
            require(type(value) is int and 0 <= value <= 100, f"{key} must be 0–100 retries.")
        elif key == "stream_idle_timeout_ms":
            require(type(value) is int and 1 <= value <= 86400000, f"{key} must be 1–86400000 milliseconds.")
        elif key == "unbounded_connection_retries":
            require(type(value) is bool, f"{key} must be true or false.")
        else:
            require(isinstance(value, str) and len(value) <= 1000, f"Invalid {key}.")



def config_of(settings: dict) -> dict:
    return {k: deepcopy(settings[k]) for k in session.CONNECTION_SETTINGS if k in settings}


def label(config: dict) -> str:
    if config.get("gateway"):
        return "Gateway"
    for spec in session.SERVICES.values():
        if identity(config)[:3] == identity(spec)[:3]:
            return spec["label"]
    return "Current connection"


def identity(config: dict) -> tuple:
    name = config.get("provider") or providers.RESPONSES
    prov = providers.get(name)
    base = str(config.get("api_base") or prov.api_base).rstrip("/")
    mode = config.get("auth") or "auto"
    if mode == "auto" and (name != providers.RESPONSES or base != prov.api_base.rstrip("/")):
        mode = "api_key"
    return (name, base, config.get("api_key_env") or prov.api_key_env, mode,
            config.get("gateway"))


def materialize(settings: dict) -> dict:
    """Migration happens only on an explicit write; merely opening Settings changes no files."""
    data = deepcopy(settings)
    profiles = data.setdefault("connections", {})
    require(isinstance(profiles, dict) and len(profiles) <= 100, "Invalid connection profiles.")
    require(all(isinstance(cid, str) and isinstance(p, dict) and isinstance(p.get("name"), str)
                and isinstance(p.get("config"), dict) for cid, p in profiles.items()),
            "Each saved connection needs an ID, a name and a configuration object.")
    cid = data.get("active_connection")
    if not cid or cid not in profiles:
        require(len(profiles) < 100, "Choose an active connection in config.json before adding another.")
        cid = "current" if "current" not in profiles else uuid.uuid4().hex[:12]
        profiles[cid] = {"name": label(config_of(data)), "config": config_of(data)}
        data["active_connection"] = cid
    session.sync_connection(data)
    return data


def activate(data: dict, cid: str) -> None:
    require(cid in data["connections"], "Connection not found.", 404)
    session.sync_connection(data)
    for key in session.CONNECTION_SETTINGS:
        data.pop(key, None)
    data.update(deepcopy(data["connections"][cid]["config"]))
    data.setdefault("provider", providers.RESPONSES)
    data["active_connection"] = cid


def switch_provider(settings: dict, name: str, extra: dict) -> tuple[dict, list[str]]:
    data = materialize(settings)
    config = {"provider": name, **{k: v for k, v in extra.items() if v is not None}}
    changed = identity(config) != identity(config_of(data))
    dropped = [k for k in session.PROVIDER_SETTINGS if k in data and k not in extra] if changed else []
    found = next((cid for cid, p in data["connections"].items()
                  if identity(p["config"]) == identity(config)), None)
    if found:
        activate(data, found)
    else:
        cid = uuid.uuid4().hex[:12]
        data["connections"][cid] = {"name": label(config), "config": config}
        activate(data, cid)
    return data, dropped


def credential(config: dict) -> dict:
    prov = providers.get(config.get("provider") or providers.RESPONSES)
    mode = config.get("auth") or "auto"
    env = (config.get("gateway") or {}).get("api_key_env") or config.get("api_key_env") or prov.api_key_env
    source = ""
    if mode == "none":
        source = "none"
    else:
        from freehand.runtime.agent import plan_signs
        if plan_signs(config):
            source = "sign-in" if auth.Store().has_login() else ""
        elif os.environ.get(env):
            source = "environment"
        elif auth.Store().api_keys().get(env):
            source = "saved"
    return {"source": source, "variable": env, "ready": bool(source),
            "saved": bool(auth.Store().api_keys().get(env))}


def overview() -> dict:
    data = materialize(session.read_settings())
    presets = [{"id": name, "name": spec["label"],
                "config": {**{k: v for k, v in spec.items() if k != "label"}, "auth": "api_key"}}
               for name, spec in session.SERVICES.items()]
    presets[:0] = [
        {"id": "custom", "name": "Custom compatible service", "config": {"provider": providers.CHAT,
         "auth": "api_key"}},
        {"id": "chatgpt", "name": "ChatGPT sign-in", "config": {"provider": providers.RESPONSES,
         "auth": "chatgpt"}},
        {"id": "ollama", "name": "Ollama (local)", "config": {"provider": providers.CHAT,
         "api_base": "http://localhost:11434/v1", "auth": "none"}},
        {"id": "lmstudio", "name": "LM Studio (local)", "config": {"provider": providers.CHAT,
         "api_base": "http://localhost:1234/v1", "auth": "none"}},
    ]
    return {"active": data["active_connection"], "items": [
        {"id": cid, "name": p["name"], "config": p["config"], "credential": credential(p["config"]),
         "default_model": session.DEFAULT_MODELS.get(p["config"].get("provider") or providers.RESPONSES)}
        for cid, p in data["connections"].items()], "presets": presets}


def validate(config: Any) -> dict:
    require(isinstance(config, dict) and set(config) <= set(session.CONNECTION_SETTINGS),
            "Unknown connection setting.")
    require(len(json.dumps(config)) <= 100_000, "Connection is too large.")
    validate_advanced(config)
    config = {k: deepcopy(v) for k, v in config.items() if v is not None}
    config.setdefault("provider", providers.RESPONSES)
    require(config.get("auth") != "none" or config["provider"] != providers.ANTHROPIC,
            "Anthropic Messages currently requires an API key; use an API-key connection.")
    if config.get("auth") == "chatgpt":
        require(config["provider"] == providers.RESPONSES and not config.get("gateway")
                and (config.get("api_base") or "https://api.openai.com/v1").rstrip("/")
                == "https://api.openai.com/v1", "ChatGPT sign-in requires the official OpenAI Responses endpoint.")
    if config.get("api_base"):
        config["api_base"] = endpoint(config["api_base"])
    return config


def mutate(request: dict) -> dict:
    operation = request.get("operation", "save")
    require(operation in ("save", "activate", "delete"), "Unknown connection operation.")
    for flag in ("default", "remove_key", "confirm"):
        require(flag not in request or type(request[flag]) is bool, f"{flag} must be true or false.")
    cid = request.get("id")
    require(cid is None or isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cid),
            "Invalid connection ID.")
    config = validate(request.get("config")) if operation == "save" else None
    if operation == "save":
        name = request.get("name")
        require(isinstance(name, str) and 0 < len(name.strip()) <= 80, "Name the connection (1–80 characters).")
        key = request.get("key")
        require(key is None or isinstance(key, str) and 0 < len(key.strip()) <= 20000, "Invalid API key.")
        require(not (key and request.get("remove_key")), "Choose either replacing or removing the key.")
    with session._settings_lock():
        data = materialize(session.read_settings())
        profiles = data["connections"]
        if cid:
            require(cid in profiles, "Connection not found.", 404)
        if operation == "save":
            if cid == data["active_connection"] or request.get("default") is True:
                require(config.get("model") or session.DEFAULT_MODELS.get(config["provider"]),
                        "Choose a default model before using this connection for new conversations.")
            require(cid or len(profiles) < 100, "At most 100 connections may be saved.")
            cid = cid or uuid.uuid4().hex[:12]
            # Custom connections get isolated credentials unless the person explicitly shares a variable.
            if not config.get("api_key_env") and not config.get("gateway") and cid != "current":
                config["api_key_env"] = f"FREEHAND_CONNECTION_{cid.upper()}_API_KEY"
            if key or request.get("remove_key"):
                env = (config.get("gateway") or {}).get("api_key_env") or config.get("api_key_env")
                env = env or providers.get(config["provider"]).api_key_env
                auth.Store().set_api_key(env, key.strip() if key else None)
            if cid == data["active_connection"]:
                for setting in session.CONNECTION_SETTINGS:
                    data.pop(setting, None)
                data.update(deepcopy(config))
            profiles[cid] = {"name": name.strip(), "config": config}
            if request.get("default") is True:
                activate(data, cid)
        elif operation == "activate":
            require(cid is not None, "Choose a connection.")
            config = profiles[cid]["config"]
            require(config.get("model") or session.DEFAULT_MODELS.get(config.get("provider") or providers.RESPONSES),
                    "Choose a default model before using this connection for new conversations.")
            activate(data, cid)
        else:
            require(cid is not None and cid != data["active_connection"],
                    "Choose another default connection before deleting this one.", 409)
            require(request.get("confirm") is True, "Confirm connection removal.")
            del profiles[cid]
        # Removing a connection never removes a shared key or changes existing sessions.
        try:
            session.write_settings(data)
        except OSError:
            require(False, "Could not save the connection. A submitted credential change may already be saved; "
                    "check disk permissions and try again.", 500)
    return {"id": cid, "ok": True}


def models(request: dict, cwd: Path) -> dict:
    from freehand import ui
    cid = request.get("id")
    data = materialize(session.read_settings())
    require(isinstance(cid, str) and cid in data["connections"], "Connection not found.", 404)
    config = data["connections"][cid]["config"]
    cfg = session.new_config(cwd, interactive=True, overrides={"provider": config.get("provider")
                                                              or providers.RESPONSES})
    # Do not let the active connection's gateway or model overrides leak into the selected connection.
    for key in (*session.CONNECTION_SETTINGS, "accounts", "model_defaults", "connection_id"):
        cfg.pop(key, None)
    prov = providers.get(config.get("provider") or providers.RESPONSES)
    cfg.update(provider=prov.name, api_base=prov.api_base, api_key_env=prov.api_key_env, auth="auto", gateway=None)
    cfg.update(config)
    gw = config.get("gateway")
    if gw:
        cfg.update(session.gateway_route(str(config.get("model") or session.DEFAULT_MODEL), gw))
    try:
        return {"models": ui.list_models(cfg), "current": cfg.get("model")}
    except Exception:
        # Third-party errors may include request headers or URLs containing secrets.
        require(False, "Could not load models. Check the endpoint, credentials and network. "
                "This service may not support model discovery; a model ID can still be entered manually.", 502)
    return {}
