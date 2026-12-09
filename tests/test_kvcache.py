"""A llama.cpp server's prompt cache kept for a session across Tenku restarts (kvcache.py): saved to one of a few
files on the server when an interactive session ends, restored when it is resumed, and only where that is safe: a
server of one model in one slot, the same model file and context as when it was saved."""
from __future__ import annotations

import json

import pytest

from tenku import kvcache, session
from tenku.runtime import auth
from test_llamacpp import fake_llamacpp, interactive, login, started


@pytest.fixture
def server(isolated_home, monkeypatch):
    srv, url = fake_llamacpp()
    login(monkeypatch, url)
    srv.state["slot"] = 85000                       # the conversation the server holds
    yield srv
    srv.shutdown()


def cfg(tmp_path):
    return session.new_config(tmp_path, interactive=True)


def test_a_saved_cache_comes_back_for_its_own_session_only(server, tmp_path):
    assert kvcache.save(cfg(tmp_path), "s1") == {"tokens": 85000, "seconds": 1.5, "file": "tenku-1.bin"}
    assert server.files == {"tenku-1.bin": 85000}
    server.state["slot"] = 300                       # another conversation took the slot
    assert kvcache.restore(cfg(tmp_path), "s2") is None
    assert kvcache.restore(cfg(tmp_path), "s1") == {"tokens": 85000, "seconds": 2.5, "file": "tenku-1.bin"}
    assert server.state["slot"] == 85000
    [entry], = json.loads(kvcache.registry_path().read_text()).values()
    assert entry["session"] == "s1" and entry["model_path"].endswith(".gguf") and entry["n_ctx"] == 32768


def test_only_a_few_files_are_used_the_oldest_given_up_first(server, tmp_path):
    session.save_setting("llamacpp_cache_files", 2)
    c = cfg(tmp_path)
    for sid in ("s1", "s2", "s1", "s3"):             # s1 saved again: its file stays its own, s2 is now oldest
        kvcache.save(c, sid)
    assert set(server.files) == {"tenku-1.bin", "tenku-2.bin"}
    assert kvcache.restore(c, "s2") is None
    assert kvcache.restore(c, "s1")["file"] == "tenku-1.bin" and kvcache.restore(c, "s3")["file"] == "tenku-2.bin"


def test_another_model_or_context_makes_a_saved_cache_useless(server, tmp_path):
    kvcache.save(cfg(tmp_path), "s1")
    server.state["model_path"] = "models/another.gguf"
    assert kvcache.restore(cfg(tmp_path), "s1") is None
    assert not [p for p in server.paths if "action=restore" in p]


def test_a_server_started_without_a_save_path_refuses(isolated_home, monkeypatch, tmp_path):
    srv, url = fake_llamacpp(save_path=False)
    try:
        login(monkeypatch, url)
        with pytest.raises(auth.HTTPError) as exc:
            kvcache.save(cfg(tmp_path), "s1")
    finally:
        srv.shutdown()
    assert exc.value.code == 501 and not kvcache.registry_path().exists()


@pytest.mark.parametrize("kind", ["slots", "router", "off"])
def test_nothing_is_saved_where_it_is_not_safe_or_not_wanted(isolated_home, monkeypatch, tmp_path, kind):
    srv, url = fake_llamacpp({"qwen4-35b": 32768, "other": 8192} if kind == "router" else None,
                             slots=2 if kind == "slots" else 1)
    try:
        login(monkeypatch, url, choose=lambda slugs: slugs[0])
        if kind == "off":
            session.save_setting("llamacpp_cache_files", 0)
        assert kvcache.save(cfg(tmp_path), "s1") is None
    finally:
        srv.shutdown()
    assert not [p for p in srv.paths if p.startswith("/slots")]


def test_a_session_keeps_its_cache_when_it_ends_and_gets_it_back_when_resumed(server, monkeypatch, tmp_path):
    app = started(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
    app.save_server_cache()
    assert server.files == {} and app.cache_saved == 0          # it did not talk to the server: nothing new
    app.agent.meta["model_calls"] += 1
    app.save_server_cache()
    assert server.files == {"tenku-1.bin": 85000} and "the server's cache kept (85.0K tokens)" in app.goodbye()

    app.agent.items = [{"role": "user", "content": "hi"}]
    app.agent.save_transcript()
    app.agent.save_meta()
    server.state["slot"] = 0
    again = started(monkeypatch, tmp_path)
    again.open(app.dir)                               # tenku -c: the same session
    assert again.resumed and again.agent.items
    flashed = []
    again.prompt = type("P", (), {"flash": lambda self, text, secs: flashed.append(text)})()
    again.restore_server_cache()
    assert server.state["slot"] == 85000
    assert flashed == ["The server's cache of this session is back: 85.0K tokens in 2s"]


def test_a_server_that_cannot_save_is_quietly_left_alone(isolated_home, monkeypatch, tmp_path):
    srv, url = fake_llamacpp(save_path=False)
    try:
        login(monkeypatch, url)
        app = interactive(tmp_path)
        monkeypatch.setattr(app, "wait", lambda label, work, tail=None: (True, work()))
        app.agent.meta["model_calls"] += 1
        app.save_server_cache()
    finally:
        srv.shutdown()
    assert app.cache_saved == 0 and "cache kept" not in app.goodbye()
