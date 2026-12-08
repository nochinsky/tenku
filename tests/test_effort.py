"""Reasoning effort: there is no built-in one. Until one is picked none is sent and the provider's server decides;
switching to a model asks for its effort (only the levels that change what is sent), remembered per model."""
from __future__ import annotations

import io

from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fakes import FakeResponses, load_runtime, make_session, say
from tenku import session, ui
from tenku.runtime import agent, providers

ALL = ui.EFFORTS + ("server",)


def interactive(tmp_path, monkeypatch, picks, **overrides):
    """An interactive session whose pickers answer with *picks* in turn (None is Esc); the titles are recorded."""
    d = session.create(tmp_path, interactive=True, overrides=overrides)
    app = ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))
    app.asked = []

    def select(title, rows, **kw):
        app.asked.append((title, [r[0] for r in rows], kw.get("initial")))
        return picks.pop(0)
    monkeypatch.setattr(app, "select", select)
    return app


def test_there_is_no_built_in_effort_and_none_is_sent_until_one_is_picked(tmp_path):
    assert agent.DEFAULT_CONFIG["reasoning_effort"] is None
    assert session.new_config(tmp_path, interactive=True)["reasoning_effort"] is None
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["reasoning"] == {}
    fake = type("A", (), {"cfg": {"model": "claude-opus-5-5", "reasoning_effort": None}, "prompt": "p", "items": [],
                          "tools": [], "request_ends": []})()
    assert "output_config" not in providers.Anthropic().params(fake)


def test_only_levels_that_change_the_request_are_offered():
    chat = {"provider": providers.CHAT, "api_base": "https://example.test/v1"}
    assert ui.effort_levels({**chat, "model": "qwen3-coder"}) == ui.EFFORTS          # sent as reasoning_effort
    assert ui.effort_levels({**chat, "model": "glm-5"}) == ()                        # thinking on whatever the level
    assert ui.effort_levels({**chat, "model": "some-local-model"}) == ()             # nothing is ever sent
    assert ui.effort_levels({"provider": providers.ANTHROPIC, "model": "claude-haiku-4-5"}) == ()
    assert ui.effort_levels({"provider": providers.ANTHROPIC, "model": "claude-opus-5-5"}) == ui.EFFORTS
    session.remember_model("gpt-x", {"reasoning_levels": ["low", "medium", "high"]})
    assert ui.effort_levels({"provider": providers.RESPONSES, "model": "gpt-x"}) == ("low", "medium", "high")
    session.remember_model("qwen3-local", {"llamacpp": True})
    assert ui.effort_levels({**chat, "model": "qwen3-local"}) == ()


def test_the_plans_model_list_says_which_efforts_a_model_takes(isolated_home, monkeypatch):
    monkeypatch.setattr(session.auth, "get_json", lambda url, token=None, timeout=60: {"models": [
        {"slug": "gpt-y", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "xhigh"}]}]})
    session.refresh_models("t", "https://chatgpt.example/v1")
    assert session.model_info("gpt-y")["reasoning_levels"] == ["low", "high", "xhigh"]


def test_switching_models_asks_for_the_effort_and_remembers_it_per_model(isolated_home, tmp_path, monkeypatch):
    session.set_default_provider("anthropic", {"api_key_env": "ANTHROPIC_API_KEY"})
    app = interactive(tmp_path, monkeypatch, [ALL.index("max"), None, None], model="claude-opus-5-5")
    app.command("/model claude-sonnet-5-5")
    title, rows, initial = app.asked[0]
    assert title == "Reasoning effort for claude-sonnet-5-5" and rows == list(ALL)
    assert initial == ALL.index("server")                    # nothing picked for it yet: nothing preselected but none
    assert app.agent.cfg["reasoning_effort"] == "max"
    assert "Model: claude-sonnet-5-5 · max" in app.c.file.getvalue()

    app.asked.clear()
    app.command("/model claude-opus-5-5")                     # never picked for opus: asked, Esc sends none
    app.asked.clear()
    app.command("/model claude-sonnet-5-5")                    # back: its effort is offered first
    assert app.asked[0][2] == ALL.index("max")

    later = session.new_config(tmp_path, interactive=True, overrides={"model": "claude-sonnet-5-5"})
    assert later["reasoning_effort"] == "max"
    assert session.new_config(tmp_path, interactive=True, overrides={"model": "claude-opus-5-5"})[
        "reasoning_effort"] is None


def test_esc_at_the_question_leaves_the_models_effort_as_it_was(isolated_home, tmp_path, monkeypatch):
    app = interactive(tmp_path, monkeypatch, [ALL.index("low"), None], provider="anthropic", model="claude-opus-5-5")
    app.command("/effort")
    assert app.agent.cfg["reasoning_effort"] == "low"
    app.command("/model claude-opus-5-5")
    assert app.agent.cfg["reasoning_effort"] == "low"


def test_effort_server_sends_none_and_a_level_the_model_lacks_is_refused(isolated_home, tmp_path, monkeypatch):
    app = interactive(tmp_path, monkeypatch, [], provider="anthropic", model="claude-opus-5-5")
    app.command("/effort high")
    app.command("/effort server")
    assert app.agent.cfg["reasoning_effort"] is None
    assert "Reasoning effort: server effort" in app.c.file.getvalue()
    session.remember_model("gpt-z", {"reasoning_levels": ["low", "high"]})
    app = interactive(tmp_path, monkeypatch, [], model="gpt-z")
    app.command("/effort max")
    assert app.agent.cfg["reasoning_effort"] is None and "effort must be one of low, high, server" in \
        app.c.file.getvalue()
