"""A local llama.cpp server (`tenku login llamacpp`): its model and context are asked of the server, and no reasoning
effort is sent, so the sampling and reasoning settings the server was started with apply."""
from __future__ import annotations

import json
import urllib.parse
from http.server import BaseHTTPRequestHandler

from fake_providers import FakeChat
from fakes import load_runtime, make_session, send_json
from tenku import cli, session, ui
from tenku.runtime import auth
from test_runtime import serve

KEY = "local-test-key"
MODEL = "qwen3-coder-30b"


def fake_llamacpp(windows=None, key=KEY):
    """GET /v1/models as llama.cpp answers it (an Ollama-style "models" list beside "data") and GET /props. With
    several *windows* ({model: n_ctx}) it is a router: /props answers for the model named in ?model=."""
    windows = windows or {MODEL: 32768}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if self.headers.get("Authorization") != f"Bearer {key}":
                send_json(self, 401, {"error": {"message": "Invalid API Key", "code": 401}})
            elif path == "/v1/models":
                send_json(self, 200, {
                    "models": [{"name": m, "model": m, "type": "model"} for m in windows],
                    "object": "list",
                    "data": [{"id": m, "object": "model", "owned_by": "llamacpp", "meta": {"n_ctx_train": 262144}}
                             for m in windows]})
            elif path == "/props":
                model = dict(urllib.parse.parse_qsl(query)).get("model") or next(iter(windows))
                send_json(self, 200, {"default_generation_settings": {"n_ctx": windows[model]}})
            else:
                send_json(self, 404, {"error": {"message": "not found"}})
    return serve(Handler)


def use_server(monkeypatch, url):
    monkeypatch.setitem(session.SERVICES, "llamacpp", {**session.SERVICES["llamacpp"], "api_base": url + "/v1"})


def test_the_model_list_reads_llamacpps_data_not_its_ollama_style_list(isolated_home):
    server, url = fake_llamacpp()
    try:
        assert auth.list_models(KEY, url + "/v1") == [{"slug": MODEL, "name": MODEL}]
        assert [m["slug"] for m in session.refresh_models(KEY, url + "/v1", "openai-chat")] == [MODEL]
    finally:
        server.shutdown()
    # the context the server runs with, not the much larger one the model was trained for
    assert session.context_window(MODEL) == 32768


def test_login_uses_the_served_model_and_sends_no_effort(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp()
    use_server(monkeypatch, url)
    try:
        said, other = cli.save_key("llama.cpp", "openai-chat", "LLAMACPP_API_KEY", KEY, default=True,
                                   service="llamacpp")
    finally:
        server.shutdown()
    assert not other and said[-1] == "New sessions use llama.cpp."
    settings = session.read_settings()
    assert settings["provider"] == "openai-chat" and settings["api_base"] == url + "/v1"
    assert settings["model"] == MODEL and settings["reasoning_effort"] is None
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == MODEL and cfg["reasoning_effort"] is None and cfg["context_window"] == 32768
    assert ui.model_effort(cfg) == f"{MODEL} · server effort"
    assert KEY not in session.settings_path().read_text()          # the key is in auth.json only

    srv = FakeChat([{"content": "hello"}])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", provider="openai-chat", model=MODEL,
                         reasoning_effort=None, pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    body = srv.requests[0]
    # qwen3 would get reasoning_effort from any other server; the local one keeps its own settings
    assert not {"reasoning_effort", "reasoning", "thinking", "enable_thinking", "temperature", "top_p"} & set(body)


def test_switching_away_and_back_keeps_each_connections_effort(isolated_home, monkeypatch):
    server, url = fake_llamacpp()
    use_server(monkeypatch, url)
    session.set_default_provider("anthropic", {"api_key_env": "ANTHROPIC_API_KEY"})
    session.save_setting("reasoning_effort", "max")
    try:
        cli.save_key("llama.cpp", "openai-chat", "LLAMACPP_API_KEY", KEY, default=True, service="llamacpp")
        assert session.read_settings()["reasoning_effort"] is None
        session.set_default_provider("anthropic", {"api_key_env": "ANTHROPIC_API_KEY"})
        assert session.read_settings()["reasoning_effort"] == "max"
        session.set_default_provider("openai-chat", cli.preset_extra("llamacpp", "openai-chat"))
        assert session.read_settings()["reasoning_effort"] is None
    finally:
        server.shutdown()


def test_a_server_that_is_not_running_is_said_and_the_key_still_saved(isolated_home, monkeypatch):
    server, url = fake_llamacpp()
    server.shutdown()
    server.server_close()
    use_server(monkeypatch, url)
    said, _ = cli.save_key("llama.cpp", "openai-chat", "LLAMACPP_API_KEY", KEY, default=True, service="llamacpp")
    assert any("No model was found" in line for line in said)
    assert auth.Store().api_keys()["LLAMACPP_API_KEY"] == KEY
    assert json.loads(session.settings_path().read_text())["provider"] == "openai-chat"


def test_login_lists_the_servers_models_to_pick_from_with_each_ones_context(isolated_home, monkeypatch, tmp_path):
    other = "qwen4-abliterated"
    server, url = fake_llamacpp({MODEL: 32768, other: 65536})
    use_server(monkeypatch, url)
    offered = []

    def choose(slugs):
        offered.append(slugs)
        return other

    try:
        cli.save_key("llama.cpp", "openai-chat", "LLAMACPP_API_KEY", KEY, default=True, service="llamacpp",
                     choose=choose)
    finally:
        server.shutdown()
    assert offered == [[MODEL, other]]
    assert session.read_settings()["model"] == other
    assert session.context_window(MODEL) == 32768 and session.context_window(other) == 65536
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == other and cfg["context_window"] == 65536 and cfg["reasoning_effort"] is None


def test_switching_llamacpp_models_asks_no_effort_and_finds_the_window(isolated_home, monkeypatch, tmp_path):
    other = "qwen4-abliterated"
    server, url = fake_llamacpp({MODEL: 32768, other: 65536})
    use_server(monkeypatch, url)
    monkeypatch.setenv("LLAMACPP_API_KEY", KEY)
    try:
        cli.save_key("llama.cpp", "openai-chat", "LLAMACPP_API_KEY", KEY, default=True, service="llamacpp")
        cache = session.models_cache()
        cache["models"][other].pop("context_window")                # as a router that had not loaded it says
        (session.auth.home() / "models.json").write_text(json.dumps(cache))
        app = interactive(tmp_path)
        asked = []
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: asked.append(title))
        monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
        app.command(f"/model {other}")
    finally:
        server.shutdown()
    assert asked == []                                               # the server's settings: nothing to ask
    assert app.agent.cfg["model"] == other and app.agent.cfg["reasoning_effort"] is None
    assert app.agent.cfg["context_window"] == 65536 and session.context_window(other) == 65536
    assert f"Model: {other} · server effort" in app.c.file.getvalue()


def interactive(tmp_path, **overrides):
    import io

    from prompt_toolkit.output import DummyOutput
    from rich.console import Console
    d = session.create(tmp_path, interactive=True, overrides=overrides)
    return ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))
