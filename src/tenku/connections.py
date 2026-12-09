"""Saved server connections: `tenku connect` switches the model server of new sessions, and the settings each
server had before are kept as a profile, so connecting to it again restores them (its model, effort, options). The
active profile's fields also stay at the top level of config.json, where everything else reads them."""
from __future__ import annotations

from copy import deepcopy
from typing import Any
import urllib.parse
import uuid

from tenku import session


class ConnectionSettingsError(ValueError):
    """config.json's saved connections are malformed; nothing is written."""


def require(condition: Any, message: str) -> None:
    if not condition:
        raise ConnectionSettingsError(message)


def config_of(settings: dict) -> dict:
    return {k: deepcopy(settings[k]) for k in session.CONNECTION_SETTINGS if k in settings}


def label(config: dict) -> str:
    """A server's name in lists: its host and port."""
    url = urllib.parse.urlsplit(identity(config)[0])
    return url.netloc or "Current connection"


def identity(config: dict) -> tuple:
    """What makes two profiles the same server: its address and the variable its key is read from."""
    base = str(config.get("api_base") or session.DEFAULT_API_BASE).rstrip("/")
    return (base, config.get("api_key_env") or session.DEFAULT_KEY_ENV)


def materialize(settings: dict) -> dict:
    """Migration happens only on an explicit write; merely reading the settings changes no files."""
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
    require(cid in data["connections"], "Connection not found.")
    session.sync_connection(data)
    for key in session.CONNECTION_SETTINGS:
        data.pop(key, None)
    data.pop("provider", None)                       # written by an older Tenku, which had several APIs
    data.update(deepcopy(data["connections"][cid]["config"]))
    data["active_connection"] = cid


def switch_server(settings: dict, extra: dict) -> tuple[dict, list[str]]:
    data = materialize(settings)
    # A null effort is kept: it means none is sent, and the server's own setting applies.
    config = {k: v for k, v in extra.items() if v is not None or k == "reasoning_effort"}
    changed = identity(config) != identity(config_of(data))
    dropped = [k for k in session.SERVER_SETTINGS if k in data and k not in extra] if changed else []
    found = next((cid for cid, p in data["connections"].items()
                  if identity(p["config"]) == identity(config)), None)
    if found:
        activate(data, found)
        data["connections"][found]["config"].update(deepcopy(config))
        data.update(deepcopy(config))
    else:
        cid = uuid.uuid4().hex[:12]
        data["connections"][cid] = {"name": label(config), "config": config}
        activate(data, cid)
    return data, dropped
