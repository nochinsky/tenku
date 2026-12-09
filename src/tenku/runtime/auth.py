"""Saved API keys and small JSON requests to a model server.

A local server may be started with a key (llama.cpp's --api-key, vLLM's --api-key). `tenku connect` keeps it in
$TENKU_HOME/auth.json (default ~/.tenku), under the name of the environment variable it stands in for, written
atomically with mode 0600. Keys are never logged or printed.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any, Iterator

import httpx2

from . import net

try:
    import fcntl
except ImportError:  # Windows: writes are not serialized across processes
    fcntl = None  # type: ignore[assignment]


def home() -> Path:
    return Path(os.environ.get("TENKU_HOME") or (Path.home() / ".tenku"))


def error_code(body: str) -> str | None:
    """The error code in a server's error body ({"error": {"code"}}, {"error": "..."} or {"code"}), if any."""
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    if isinstance(err, dict):
        return err.get("code") or err.get("type")
    return err if isinstance(err, str) else data.get("code")


class HTTPError(Exception):
    """The server answered with an error status; *body* is its answer."""

    def __init__(self, code: int, body: str) -> None:
        super().__init__(f"HTTP {code}")
        self.code, self.body = code, body


def _request(method: str, url: str, timeout: float, **kwargs: Any) -> bytes:
    """One request; HTTPError for an error status, and a built-in network exception (ConnectionError,
    TimeoutError, ...) when the server cannot be reached."""
    try:
        with net.client(url, timeout) as http:
            resp = http.request(method, url, **kwargs)
    except httpx2.TransportError as exc:
        raise net.translate(exc) from None
    if resp.status_code >= 400:
        raise HTTPError(resp.status_code, resp.text)
    return resp.content


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return json.loads(_request("GET", url, timeout, headers=headers))


def post_json(url: str, body: Any, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw = _request("POST", url, timeout, json=body, headers=headers)
    return json.loads(raw) if raw.strip() else {}


# ----------------------------------------------------------------------------------------------------------------- #
class Store:
    """auth.json: {"api_keys": {<variable name>: <key>}}. A file written by an older Tenku may hold more; it is kept."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else home()
        self.path = self.root / "auth.json"

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _write_private(self, path: Path, text: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)

    def save(self, data: dict[str, Any]) -> None:
        self._write_private(self.path, json.dumps(data, indent=1) + "\n")

    def api_keys(self) -> dict[str, str]:
        """API keys saved with `tenku connect`, each under the name of the environment variable it stands in for."""
        try:
            keys = self.load().get("api_keys")
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in keys.items() if isinstance(v, str) and v} if isinstance(keys, dict) else {}

    def set_api_key(self, name: str, value: str | None) -> bool:
        """Save a key under *name*, or remove it with None. Returns whether anything changed."""
        with self._locked():
            data = self.load()
            keys = data.get("api_keys") if isinstance(data.get("api_keys"), dict) else {}
            if value is None and name not in keys:
                return False
            if value is None:
                keys.pop(name)
            elif keys.get(name) == value:
                return False
            else:
                keys[name] = value
            data["api_keys"] = keys
            self.save(data)
            return True

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize read-modify-write of auth.json across Tenku processes."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.root / "auth.lock", "a") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl:
                    fcntl.flock(f, fcntl.LOCK_UN)
