"""A local llama.cpp server (`tenku connect`): where it is is asked first, then the model is picked from the
ones it serves; each one's context is the one the server runs it with; the sampling settings the server was started
with apply, and its reasoning effort until one of the efforts its /props lists is picked. Both kinds of server are
faked: one that serves one model, and a router (several models, loaded on demand) as llama.cpp's own answers show
them."""
from __future__ import annotations

import base64
import io
import json
import urllib.parse
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fake_providers import FakeChat
from fakes import load_runtime, make_session, send_json
from tenku import cli, session, ui
from tenku.runtime import auth, providers
from tenku.runtime.agent import image_size
from test_runtime import serve

KEY = "local-test-key"
MODEL = "qwen4-35b"
OTHER = "qwen4-35b-obliterated"


def fake_llamacpp(windows=None, key=KEY, router=None, levels=None, slots=1, save_path=True):
    """GET /v1/models and GET /props as llama.cpp answers them. *windows* is {model: the --ctx-size it runs with}.
    One model: no launch arguments listed, /props says its n_ctx. Several (a router): each entry has the arguments
    it is started with and a context_length that is what the model was trained for, and /props for a model would
    load it. *levels*: the efforts /props lists for every model's chat template (None: an older server that does
    not say). *slots* is its --parallel; *save_path* whether it was started with --slot-save-path, so that
    POST /slots/0?action=save|restore works: the files it holds are .files ({name: tokens}), and the slot's tokens
    are .state["slot"]. The paths asked for are kept in .paths."""
    windows = windows or {MODEL: 32768}
    router = len(windows) > 1 if router is None else router
    paths, auth_headers = [], []
    state = {"levels": levels, "model_path": "models/qwen4-35b-IQ3_XXS.gguf", "slot": 0}
    files: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            paths.append(self.path)
            auth_headers.append(self.headers.get("Authorization"))
            path, _, query = self.path.partition("?")
            if self.headers.get("Authorization") != f"Bearer {key}":
                send_json(self, 401, {"error": {"message": "Invalid API Key", "code": 401}})
            elif path == "/v1/models":
                data = []
                for n, (m, ctx) in enumerate(windows.items()):
                    entry = {"id": m, "object": "model", "owned_by": "llamacpp", "meta": {"n_ctx_train": 1048576}}
                    if router:
                        entry.update(context_length=1048576, source="preset", status={
                            "value": "loaded" if n == 0 else "unloaded",
                            "args": ["llama-server", "--jinja", "--temperature", "1.0", "--ctx-size", str(ctx),
                                     "--parallel", "1", "--alias", m]})
                    data.append(entry)
                send_json(self, 200, {"models": [{"name": m, "model": m, "type": "model"} for m in windows],
                                      "object": "list", "data": data})
            elif path == "/props":
                model = dict(urllib.parse.parse_qsl(query)).get("model")
                n_ctx = 0 if router and not model else windows[model or next(iter(windows))]
                props = {"default_generation_settings": {"n_ctx": n_ctx}, "total_slots": slots,
                         "model_path": state["model_path"]}
                if state["levels"] is not None:
                    props["chat_template_caps"] = {"supports_reasoning_effort": bool(state["levels"]),
                                                   "supports_tools": True, "reasoning_effort_levels": state["levels"]}
                send_json(self, 200, props)
            else:
                send_json(self, 404, {"error": {"message": "not found"}})

        def do_POST(self):
            paths.append(self.path)
            path, _, query = self.path.partition("?")
            action = dict(urllib.parse.parse_qsl(query)).get("action")
            name = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}").get("filename")
            if self.headers.get("Authorization") != f"Bearer {key}":
                send_json(self, 401, {"error": {"message": "Invalid API Key", "code": 401}})
            elif path != "/slots/0" or action not in ("save", "restore"):
                send_json(self, 404, {"error": {"message": "not found"}})
            elif not save_path:
                send_json(self, 501, {"error": {"code": 501, "type": "not_supported_error", "message":
                                                "This server does not support slots action."}})
            elif action == "save":
                files[name] = state["slot"]
                send_json(self, 200, {"id_slot": 0, "filename": name, "n_saved": state["slot"],
                                      "n_written": state["slot"] * 1000, "timings": {"save_ms": 1500.0}})
            elif name not in files:
                send_json(self, 400, {"error": {"code": 400, "message": "failed to restore slot"}})
            else:
                state["slot"] = files[name]
                send_json(self, 200, {"id_slot": 0, "filename": name, "n_restored": files[name],
                                      "n_read": files[name] * 1000, "timings": {"restore_ms": 2500.0}})
    server, url = serve(Handler)
    server.paths, server.auth, server.state, server.files = paths, auth_headers, state, files
    return server, url


def connect(url, **kw):
    """`tenku connect` with the server at *url* and its key; returns what it said."""
    return cli.connect_server(cli.server_address(url), KEY, **kw)[1]


def interactive(tmp_path, **overrides):
    d = session.create(tmp_path, interactive=True, overrides=overrides)
    return ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))


def test_the_model_list_reads_llamacpps_data_not_its_ollama_style_list(isolated_home):
    server, url = fake_llamacpp()
    try:
        assert [m["slug"] for m in session.refresh_models(KEY, url + "/v1")] == [MODEL]
    finally:
        server.shutdown()
    assert session.model_info(MODEL)["llamacpp"] is True


def test_a_routers_context_is_its_launch_size_not_what_the_model_was_trained_for(isolated_home, monkeypatch):
    server, url = fake_llamacpp({MODEL: 262144, OTHER: 131072})
    try:
        said = connect(url, choose=lambda slugs: OTHER)
    finally:
        server.shutdown()
    assert said[-1] == f"New sessions use {url} with {OTHER}." and session.read_settings()["model"] == OTHER
    assert session.context_window(MODEL) == 262144 and session.context_window(OTHER) == 131072   # not 1048576
    assert not [p for p in server.paths if p.endswith("=" + OTHER)]      # asking would load a model just for that


def test_launch_arguments_share_the_context_among_parallel_slots():
    entry = {"status": {"args": ["--ctx-size", "65536", "--parallel", "4"]}}
    assert session.llamacpp_launch_context(entry) == 16384
    assert session.llamacpp_launch_context({"status": {"args": ["-c=8192"]}}) == 8192
    assert session.llamacpp_launch_context({"status": {"value": "loaded"}}) is None
    assert session.llamacpp_launch_context({}) is None


def test_one_model_server_gets_its_context_from_props(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 32768})
    try:
        said = connect(url)
    finally:
        server.shutdown()
    assert said[-1] == f"New sessions use {url} with {MODEL}." and said[0].startswith("The key is saved in ")
    settings = session.read_settings()
    assert "provider" not in settings and settings["api_base"] == url + "/v1"
    assert settings["model"] == MODEL and settings.get("reasoning_effort") is None
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == MODEL and cfg["reasoning_effort"] is None and cfg["context_window"] == 32768
    assert ui.model_effort(cfg) == f"{MODEL} · server effort"
    assert KEY not in session.settings_path().read_text()          # the key is in auth.json only
    assert auth.Store().api_keys() == {"TENKU_API_KEY": KEY}


def test_nothing_but_the_conversation_is_sent(tmp_path):
    srv = FakeChat([{"content": "hello"}])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", model="qwen3-coder",
                         reasoning_effort=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    # qwen3 gets reasoning_effort from other servers; a local one keeps the settings it was started with
    assert not {"reasoning_effort", "reasoning", "thinking", "enable_thinking", "temperature", "top_p"} & set(
        srv.requests[0])


def test_switching_away_and_back_keeps_each_connections_effort(isolated_home, monkeypatch):
    server, url = fake_llamacpp()
    session.set_server({"api_base": "http://gpu-box:8000/v1", "model": "devstral"})
    session.save_setting("reasoning_effort", "max")
    try:
        connect(url)
        assert session.read_settings().get("reasoning_effort") is None
        session.set_server({"api_base": "http://gpu-box:8000/v1"})
        assert session.read_settings()["reasoning_effort"] == "max"
        connect(url)
        assert session.read_settings().get("reasoning_effort") is None
    finally:
        server.shutdown()


def test_a_server_that_is_not_there_is_said_and_the_key_and_address_kept(isolated_home, monkeypatch):
    server, url = fake_llamacpp()
    server.shutdown()
    server.server_close()
    said = connect(url)
    assert said[-2].startswith(f"Could not reach the server at {url}:") and "/model lists its models" in said[-2]
    assert auth.Store().api_keys()["TENKU_API_KEY"] == KEY
    assert session.read_settings()["api_base"] == url + "/v1"
    assert session.saved_api_base() == url + "/v1"                          # offered first next time


def test_a_wrong_key_is_said_as_such(isolated_home, monkeypatch):
    server, url = fake_llamacpp(key="the-right-one")
    try:
        said = connect(url)
    finally:
        server.shutdown()
    assert any(line.startswith(f"The server at {url} refused the key (HTTP 401)") for line in said)


@pytest.mark.parametrize("typed, base", [
    ("127.0.0.1:8080", "http://127.0.0.1:8080/v1"),
    ("192.168.1.20", "http://192.168.1.20:8080/v1"),              # llama.cpp's port when none is given
    ("http://gpu-box:9000/", "http://gpu-box:9000/v1"),
    ("http://gpu-box", "http://gpu-box/v1"),                       # a URL means what it says
    ("https://llm.example.com/v1", "https://llm.example.com/v1"),
])
def test_an_address_is_taken_as_typed(typed, base):
    assert cli.server_address(typed) == base


@pytest.mark.parametrize("typed", ["", "not an address", "ftp://x"])
def test_what_is_not_an_address_is_refused(typed):
    with pytest.raises(ValueError):
        cli.server_address(typed)


def test_connect_asks_where_the_server_is_then_the_key_then_the_model(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 262144, OTHER: 131072})
    app = interactive(tmp_path)
    asked = []

    def ask(title, subtitle="", default=""):
        asked.append(("ask", title, default))
        return url
    monkeypatch.setattr(app, "ask", ask)
    monkeypatch.setattr(app, "secret", lambda title, subtitle="", **kw: asked.append(("secret", title)) or KEY)
    monkeypatch.setattr(app, "select", lambda title, rows, **kw: asked.append(("select", title, rows)) or 1)
    monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (asked.append(("wait", label)), (True, work()))[1])
    try:
        assert app.connect() is True
    finally:
        server.shutdown()
    assert asked[0] == ("ask", "Model server", "http://127.0.0.1:8080")
    assert asked[1] == ("secret", "API key")
    assert asked[2] == ("wait", f"Asking {url} for its models")          # the screen says what it waits for
    assert asked[3] == ("select", "Which model?", [(MODEL, "262,144 tokens of context"),
                                                     (OTHER, "131,072 tokens of context")])
    assert session.read_settings()["model"] == OTHER
    assert app.agent.cfg["api_base"] == url + "/v1" and app.agent.cfg["model"] == OTHER     # this session too
    assert app.agent.cfg["context_window"] == 131072


def test_a_saved_key_can_be_kept_replaced_or_removed(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp()
    try:
        connect(url)
        app = interactive(tmp_path)
        monkeypatch.setattr(app, "ask", lambda *a, **k: url)
        monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
        monkeypatch.setattr(app, "secret", lambda *a, **k: pytest.fail("a saved key is not asked for again"))
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: 0)          # keep it
        assert app.connect() is True and auth.Store().api_keys() == {"TENKU_API_KEY": KEY}
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: 1)          # enter another
        monkeypatch.setattr(app, "secret", lambda *a, **k: "another-key")
        app.connect()
        assert auth.Store().api_keys() == {"TENKU_API_KEY": "another-key"}
        assert "refused the key (HTTP 401)" in app.c.file.getvalue()
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: 2)          # remove it
        app.connect()
        assert auth.Store().api_keys() == {} and "Removed the saved key (TENKU_API_KEY)." in app.c.file.getvalue()
    finally:
        server.shutdown()


def test_esc_at_the_address_changes_nothing(isolated_home, monkeypatch, tmp_path):
    app = interactive(tmp_path)
    monkeypatch.setattr(app, "ask", lambda *a, **k: None)
    monkeypatch.setattr(app, "secret", lambda *a, **k: pytest.fail("the key was asked for"))
    assert app.connect() is False
    assert "TENKU_API_KEY" not in auth.Store().api_keys() and "Nothing was changed." in app.c.file.getvalue()
    assert "api_base" not in session.read_settings()


def test_the_command_line_takes_the_address_as_an_option(isolated_home, monkeypatch, capsys):
    server, url = fake_llamacpp()
    monkeypatch.setattr(cli, "read_secret", lambda prompt: KEY)
    try:
        assert cli.main(["connect", url]) == 0
    finally:
        server.shutdown()
    assert session.read_settings()["api_base"] == url + "/v1" and session.read_settings()["model"] == MODEL
    assert f"Asking {url} for its models..." in capsys.readouterr().err


def test_switching_models_asks_no_effort_and_finds_a_missing_window(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 32768, OTHER: 65536}, router=False)    # no launch arguments listed
    try:
        connect(url, choose=lambda slugs: MODEL)
        app = interactive(tmp_path)
        asked = []
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: asked.append(title))
        monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
        app.command(f"/model {OTHER}")
    finally:
        server.shutdown()
    assert asked == []                                               # the server's settings: nothing to ask
    assert app.agent.cfg["model"] == OTHER and app.agent.cfg["reasoning_effort"] is None
    assert app.agent.cfg["context_window"] == 65536 and session.context_window(OTHER) == 65536
    assert f"Model: {OTHER} · server effort" in app.c.file.getvalue()


def started(monkeypatch, tmp_path):
    """An interactive session whose background work runs at once, so its outcome can be checked."""
    real = ui.threading.Thread

    def thread(target, name=None, **kw):
        return SimpleNamespace(start=target) if name in ("tenku-models", "tenku-kvcache") \
            else real(target=target, name=name, **kw)
    monkeypatch.setattr(ui.threading, "Thread", thread)
    return interactive(tmp_path)


def test_a_stale_context_is_corrected_when_a_session_starts(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 262144, OTHER: 131072})
    try:
        connect(url, choose=lambda slugs: MODEL)
        session.remember_model(MODEL, {"context_window": 1048576})     # as Tenku 0.3.0 cached it
        app = started(monkeypatch, tmp_path)
        assert app.agent.cfg["context_window"] == 1048576               # what the session was made with
        app.refresh_models_later()
    finally:
        server.shutdown()
    assert app.agent.cfg["context_window"] == 262144 and session.context_window(MODEL) == 262144
    assert json.loads((app.dir / "config.json").read_text())["context_window"] == 262144


def test_a_single_model_servers_context_is_refreshed_from_props(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 32768})
    try:
        connect(url)
        session.remember_model(MODEL, {"context_window": 1048576})
        app = started(monkeypatch, tmp_path)
        app.refresh_models_later()
    finally:
        server.shutdown()
    assert app.agent.cfg["context_window"] == 32768


def test_the_model_list_is_refreshed_with_the_servers_own_key(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 262144, OTHER: 131072})
    monkeypatch.setenv("OTHER_SERVER_KEY", "not-this-one")
    try:
        connect(url, choose=lambda slugs: MODEL)
        session.remember_model(MODEL, {"llamacpp": False})              # not known as llama.cpp: no refresh
        cache = session.models_cache()
        (session.auth.home() / "models.json").write_text(json.dumps({**cache, "fetched": 0}))   # a day old
        app = started(monkeypatch, tmp_path)
        app.refresh_models_later()
        session.remember_model(MODEL, {"llamacpp": True})               # known: refreshed with its own key
        app.refresh_models_later()
    finally:
        server.shutdown()
    assert server.auth and set(server.auth) == {f"Bearer {KEY}"}


LEVELS = ["low", "high", "xhigh"]


def test_the_efforts_a_server_lists_are_offered_and_sent(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 32768}, levels=LEVELS)
    try:
        connect(url)
    finally:
        server.shutdown()
    assert session.model_info(MODEL)["reasoning_levels"] == LEVELS
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["reasoning_effort"] is None and cfg["reasoning_levels"] == LEVELS    # the server's own until picked
    assert cfg["server_progress"] is True                                         # its progress reading prompts
    assert ui.effort_levels(cfg) == tuple(LEVELS)
    app = interactive(tmp_path)
    asked = []
    monkeypatch.setattr(app, "select", lambda title, rows, **kw: asked.append([r[0] for r in rows]) or 0)
    app.command("/effort")
    assert asked == [LEVELS + ["server"]] and app.agent.cfg["reasoning_effort"] == "low"
    assert session.read_settings()["model_options"][MODEL]["reasoning_effort"] == "low"    # kept for the model


@pytest.mark.parametrize("model, effort, levels, sent", [
    ("gemma-5-27b", "low", LEVELS, "low"),           # the server's list counts, not the model's name
    ("qwen4-35b", "medium", LEVELS, None),           # one it does not list is not sent (it would be refused)
    ("qwen4-35b", "high", [], None),                 # a template without efforts
    ("gemma-5-27b", "low", None, None),              # not listed (an older server): decided by the name
    ("qwen4-35b", None, LEVELS, None),               # none picked: the server's default
])
def test_only_a_listed_effort_is_sent(tmp_path, model, effort, levels, sent):
    srv = FakeChat([{"content": "hello"}])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", model=model,
                         reasoning_effort=effort, reasoning_levels=levels)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0].get("reasoning_effort") == sent


def test_switching_to_a_routers_model_asks_its_efforts(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 262144, OTHER: 131072}, levels=LEVELS)
    try:
        connect(url, choose=lambda slugs: MODEL)
        assert "reasoning_levels" not in session.model_info(OTHER)          # not loaded: not asked on connecting
        app = interactive(tmp_path)
        asked = []
        monkeypatch.setattr(app, "select", lambda title, rows, **kw: asked.append([r[0] for r in rows]) or 2)
        monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
        app.command(f"/model {OTHER}")
    finally:
        server.shutdown()
    assert server.paths[-1] == "/props?model=" + OTHER                    # it is used now: loading it is fine
    assert asked == [LEVELS + ["server"]]
    assert app.agent.cfg["reasoning_levels"] == LEVELS and app.agent.cfg["reasoning_effort"] == "xhigh"
    assert app.agent.cfg["context_window"] == 131072
    assert f"Model: {OTHER} · xhigh" in app.c.file.getvalue()


def test_a_restarted_server_s_efforts_reach_a_session_when_it_starts(isolated_home, monkeypatch, tmp_path):
    server, url = fake_llamacpp({MODEL: 32768})                         # an older server: no efforts listed
    try:
        connect(url)
        app = started(monkeypatch, tmp_path)
        assert app.agent.cfg["reasoning_levels"] is None and ui.effort_levels(app.agent.cfg) == ()
        server.state["levels"] = LEVELS                                  # restarted after an update
        app.refresh_models_later()
    finally:
        server.shutdown()
    assert app.agent.cfg["reasoning_levels"] == LEVELS and ui.effort_levels(app.agent.cfg) == tuple(LEVELS)
    assert json.loads((app.dir / "config.json").read_text())["reasoning_levels"] == LEVELS


def timings(prompt=1200, prompt_ms=800.0, cached=30000, out=240, out_ms=4000.0):
    """llama.cpp's timings of one reply, as it sends them with the last chunk."""
    return {"cache_n": cached, "prompt_n": prompt, "prompt_ms": prompt_ms,
            "prompt_per_second": prompt / prompt_ms * 1e3, "predicted_n": out, "predicted_ms": out_ms,
            "predicted_per_second": out / out_ms * 1e3}


@pytest.mark.parametrize("json_reply", [False, True])
def test_the_servers_timings_are_kept_and_summed(tmp_path, json_reply):
    first = {"tool_calls": [("bash", {"command": "echo hello > hello.txt"})], "timings": timings()}
    last = {"content": "done", "timings": timings(prompt=300, prompt_ms=200.0, out=60, out_ms=1000.0)}
    srv = FakeChat([("json", first), ("json", last)] if json_reply else [first, last])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", model=MODEL,
                         stream=not json_reply)
        agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    assert agent.meta["server"] == {"prompt_tokens": 1500, "prompt_s": 1.0, "output_tokens": 300, "output_s": 5.0}
    assert agent.meta["last_timings"]["output_tokens"] == 60
    calls = [e for e in map(json.loads, (h / "log" / "journal.jsonl").read_text().splitlines())
             if e["kind"] == "model_call" and "timings" in e]
    assert [c["timings"]["prompt_tokens"] for c in calls] == [1200, 300]
    assert ui.footer_parts(agent)[1] == "60 tok/s"
    assert ui.server_text(agent.meta) == ("The server read 1.5K tokens in 1s (1,500 tok/s) · "
                                          "wrote 300 tokens in 5s (60 tok/s)")


def test_a_server_without_timings_shows_no_speed(tmp_path):
    srv = FakeChat([{"content": "done"}])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", model=MODEL)
        agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    assert "server" not in agent.meta and ui.footer_parts(agent)[1] == "" and ui.server_text(agent.meta) == ""


def test_a_reply_too_short_to_time_shows_no_speed():
    agent = SimpleNamespace(meta={"last_timings": timings(out=5, out_ms=50.0), "input_tokens": 1},
                            cfg={"model": MODEL})
    assert ui.footer_parts(agent)[1] == ""


@pytest.mark.parametrize("t, said", [
    (timings(prompt=85000, prompt_ms=41000.0, cached=200), "Not cached: the server read 85.0K tokens of the "
                                                            "conversation again (41s)"),
    (timings(prompt=2000, prompt_ms=41000.0, cached=0), None),                       # little to read, however slow
    (timings(prompt=6000, prompt_ms=3000.0, cached=0), None),                        # quick enough not to matter
    (timings(prompt=6000, prompt_ms=9000.0, cached=90000), None),                    # mostly cached
])
def test_a_missed_cache_is_said_in_the_scrollback(t, said):
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=120, highlight=False))
    r("timings", {"context_tokens": 90000, **providers.Chat.timings(t)})
    assert (said in buf.getvalue()) if said else "Not cached" not in buf.getvalue()


def test_usage_says_what_the_server_did(isolated_home, tmp_path):
    app = interactive(tmp_path)
    app.agent.meta["server"] = {"prompt_tokens": 90000, "prompt_s": 60.0, "output_tokens": 3000, "output_s": 50.0}
    app.command("/usage")
    assert "The server read 90.0K tokens in 1m 00s (1,500 tok/s) · wrote 3.0K tokens in 50s (60 tok/s)" in \
        app.c.file.getvalue()


FILE_LINK_INTO_TRANSCRIPT = "\n".join([
    "python3 - <<'PY'",
    "import json, os",
    "from pathlib import Path",
    "p = Path(os.environ['TENKU_SESSION']) / 'transcript.json'",
    "t = json.loads(p.read_text())",
    "t['items'].append({'role': 'user', 'content': [{'type': 'text', 'text': 'Montage:'},",
    "    {'type': 'image_url', 'image_url': 'file:///tmp/montage.png'}]})",
    "p.write_text(json.dumps(t))",
    "PY",
])


def test_an_image_the_server_cannot_read_is_taken_back_not_left_to_block_the_session(tmp_path):
    """llama.cpp answers 500 for an image part that is a link, not base64 data: the edit is taken back and the model
    told, as with the 400 other APIs give, instead of every later request failing on it."""
    def reply(body):
        linked = any(isinstance(m.get("content"), list) and any(c.get("type") == "image_url" for c in m["content"])
                     for m in body["messages"])
        return ("error", 500, {"error": {"code": 500, "message": "Invalid base64 value", "type": "server_error"}}) \
            if linked else {"content": "recovered"}
    srv = FakeChat([{"tool_calls": [("bash", {"command": FILE_LINK_INTO_TRANSCRIPT})]}, reply, reply])
    try:
        h = make_session(tmp_path / "s", srv.url + "/v1", model=MODEL,
                         request_max_retries=0, stream_max_retries=0)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    items = json.loads((h / "transcript.json").read_text())["items"]
    assert not [i for i in items if isinstance(i.get("content"), list)]          # the link is gone
    assert any("rejected your edited transcript (HTTP 500)" in str(i.get("content")) for i in items)
    assert json.loads((h / ".state" / "meta.json").read_text())["status"] == "done"


@pytest.mark.parametrize("payload, shown", [
    ("file:///home/ektor/vid/montage.png", "a link, not image data (file:///home/ektor/vid/montage.png)"),
    ("/home/ektor/vid/montage.png", "a link, not image data (/home/ektor/vid/montage.png)"),
    ("data:image/png;base64," + base64.b64encode(
        b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (640).to_bytes(4, "big") + (480).to_bytes(4, "big")).decode(),
     "640×480"),
    ("/9j/" + "A" * 2000, "1 KB"),                   # raw base64 of a JPEG starts with a slash: still data
])
def test_an_image_that_is_a_link_is_said_to_be_one(payload, shown):
    assert ui.viewed_note([image_size(payload)]) == f"1 image · {shown}"


def test_the_chat_prompt_shows_what_an_image_part_is(tmp_path):
    h = make_session(tmp_path / "s", "http://127.0.0.1:1/v1", model=MODEL)
    agent = load_runtime(h).Agent(h)
    agent.start()
    assert '{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}' in agent.prompt
