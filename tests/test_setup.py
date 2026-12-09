"""Getting set up and scripting: settings that cannot be read, the model server and its key, headless sessions."""
from __future__ import annotations

import io
import json
import stat
import sys

import pytest

from fakes import FakeModel, call, first_text, say, user_texts
from repl_driver import Driver, wait_until
from tenku import cli, session
from tenku.runtime import auth, providers


# ---- settings ------------------------------------------------------------------------------------------------------ #
def test_settings_that_are_not_valid_json_stop_the_command_line_and_are_never_written_over(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    broken = '{"model": "gpt-6-astra", "api_base": "http://127.0.0.1:4000/v1",\n "theme": "dark",}\n'
    (isolated_home / "config.json").write_text(broken)

    assert cli.main(["sessions"]) == 2
    err = capsys.readouterr().err
    assert "config.json is not valid JSON (line 2, column " in err and "Fix it" in err
    with pytest.raises(session.SettingsError):
        session.save_setting("theme", "light")          # e.g. /theme in a session that was already open
    assert (isolated_home / "config.json").read_text() == broken
    assert session.load_settings() == {}


def test_settings_must_be_a_json_object(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.json").write_text('["model"]\n')
    assert cli.main(["status"]) == 2
    assert "must hold a JSON object" in capsys.readouterr().err


def test_a_setting_is_saved_next_to_the_others(isolated_home):
    session.save_setting("model", "gpt-6-astra")
    session.save_setting("theme", "light")
    assert json.loads((isolated_home / "config.json").read_text()) == {"model": "gpt-6-astra", "theme": "light"}
    names = sorted(p.name for p in isolated_home.iterdir())
    assert "config.json" in names and not any(n.endswith(".tmp") for n in names)   # no temporary file is left


# ---- the model server ---------------------------------------------------------------------------------------------- #
def test_print_mode_without_a_server_says_how_to_set_one_up_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "say hi"]) == 2
    err = capsys.readouterr().err
    assert "No model server is set up yet" in err and "tenku connect" in err
    assert cli.main(["models"]) == 1 and "tenku connect" in capsys.readouterr().err
    assert not list(session.sessions_dir().iterdir())                         # no session is left behind


def test_an_address_is_all_a_session_needs_and_old_cloud_settings_are_ignored(isolated_home, tmp_path):
    assert session.setup_problem({"api_base": "http://127.0.0.1:11434/v1"}) is None      # no key, no model: fine
    assert "tenku connect" in session.setup_problem({"model": "qwen3-coder"})
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY"})
    session.save_setting("provider", "anthropic")
    session.save_setting("auth", "chatgpt")
    cfg = session.new_config(tmp_path, interactive=True)
    assert not {"provider", "gateway", "accounts", "auth"} & set(cfg) and cfg["api_base"] is None


def test_connect_keeps_the_key_private_and_it_signs_requests(tmp_path, monkeypatch, capsys, isolated_home):
    srv = FakeModel([[say("hi")], [say("hi")]])
    try:
        monkeypatch.setattr(cli, "read_secret", lambda prompt: "sk-saved-key")
        assert cli.main(["connect", srv.url]) == 0
        out = capsys.readouterr()
        assert f"New sessions use {cli.shown_address(srv.url)} with fake." in out.out
        assert "sk-saved-key" not in out.out + out.err
        assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
        assert providers.api_key("TENKU_API_KEY") == "sk-saved-key"
        assert "sk-saved-key" not in session.settings_path().read_text()
        assert cli.main(["status"]) == 0
        out = capsys.readouterr()
        assert "API key (TENKU_API_KEY): saved in" in out.out and "Model: fake" in out.out
        assert "sk-saved-key" not in out.out + out.err
        assert cli.main(["models"]) == 0 and capsys.readouterr().out == "fake\n"

        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[0]["Authorization"] == "Bearer sk-saved-key"
        monkeypatch.setenv("TENKU_API_KEY", "sk-from-env")                    # the environment comes first
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[1]["Authorization"] == "Bearer sk-from-env"
        monkeypatch.delenv("TENKU_API_KEY")

        monkeypatch.setattr(cli, "read_secret", lambda prompt: "")            # Enter keeps the saved key
        assert cli.main(["connect", srv.url]) == 0
        assert providers.api_key("TENKU_API_KEY") == "sk-saved-key"
        assert cli.main(["connect", srv.url, "--no-key"]) == 0
        assert "Removed the saved key (TENKU_API_KEY)." in capsys.readouterr().out
        assert auth.Store().api_keys() == {}
    finally:
        srv.close()


def test_a_key_is_saved_under_the_name_config_json_uses(isolated_home, monkeypatch, capsys):
    session.save_setting("api_key_env", "GATEWAY_API_KEY")
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "gw-key")
    assert cli.main(["connect", "127.0.0.1:1"]) == 0                         # nothing there: said, and kept
    assert "Could not reach the server at http://127.0.0.1:1" in capsys.readouterr().out
    assert auth.Store().api_keys() == {"GATEWAY_API_KEY": "gw-key"}
    assert session.read_settings()["api_base"] == "http://127.0.0.1:1/v1"


def test_a_message_without_a_server_is_kept_in_the_input_and_nothing_is_sent(tmp_path):
    session.save_setting("api_base", "http://127.0.0.1:1/v1")               # so the session starts at the input
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    drv.app.agent.cfg["api_base"] = None
    drv.send("hello there\r")
    wait_until(lambda: drv.app.asking == "Model server", what="the question where the server is")
    drv.send("\x1b")                                                          # not now
    wait_until(lambda: drv.app.prompt.app.is_running and drv.app.prompt.buffer.text == "hello there",
               what="the message back in the input")
    assert not drv.app.busy and drv.app.prefill == "" and drv.app.turns_started == 0
    assert "Nothing was changed. /connect asks again." in drv.out
    drv.send("\x15")                                                          # ctrl+u: clear the input, then leave
    drv.quit()


# ---- what the first message carries -------------------------------------------------------------------------------- #
def test_only_the_projects_instructions_are_loaded_never_a_global_file(tmp_path, isolated_home):
    (tmp_path / "AGENTS.md").write_text("project rules")
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "AGENTS.md").write_text("always answer in French\n")      # a global file is not read
    block = session.context_block(tmp_path)
    assert f'<project_instructions path="{tmp_path / "AGENTS.md"}">\nproject rules\n</project_instructions>' in block
    assert "French" not in block and "<skills>" not in block
    untrusted = session.context_block(tmp_path, project=False)
    assert "project rules" not in untrusted and "French" not in untrusted        # an untrusted folder: environment only


def test_skills_come_only_from_a_trusted_project_and_are_named_with_their_description(
        tmp_path, isolated_home, capsys, monkeypatch):
    global_skill = isolated_home / "skills" / "ignored"                      # there are no global skills
    global_skill.mkdir(parents=True)
    (global_skill / "SKILL.md").write_text("---\nname: ignored\ndescription: never listed\n---\n")
    mine = tmp_path / ".tenku" / "skills" / "release"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: release\ndescription: >\n  Cut a release:\n  tag, build, publish.\n"
                                   "---\n# Steps\n")
    theirs = tmp_path / ".agents" / "skills" / "db-migrations"
    theirs.mkdir(parents=True)
    (theirs / "SKILL.md").write_text('---\ndescription: "Write and test a schema migration"\n---\nbody\n')
    (tmp_path / ".agents" / "skills" / "not-a-skill").mkdir()

    found = session.skills(tmp_path)
    assert sorted((s["name"], s["description"]) for s in found) == [
        ("db-migrations", "Write and test a schema migration"), ("release", "Cut a release: tag, build, publish.")]
    block = session.context_block(tmp_path)
    assert f"- release: Cut a release: tag, build, publish. ({mine / 'SKILL.md'})" in block
    assert f"- db-migrations: Write and test a schema migration ({theirs / 'SKILL.md'})" in block
    assert "# Steps" not in block                                             # the model reads a skill when it wants it
    assert "<skills>" not in session.context_block(tmp_path, project=False)  # an untrusted folder: none at all

    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" not in out and "db-migrations" not in out and "not trusted" in out   # undecided folder
    session.set_trust(tmp_path, True)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" in out and str(theirs / "SKILL.md") in out and "ignored" not in out


# ---- headless ------------------------------------------------------------------------------------------------------ #
def test_print_mode_continues_the_last_session_of_the_directory(tmp_path, monkeypatch, capsys):
    srv = FakeModel([[say("first done")], [say("The second answer.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task"]) == 0
        assert cli.main(["-c", "--model", "other-model", "-p", "and now this"]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out == "first done\nThe second answer.\n"
    users = user_texts(srv.requests[1]["messages"])
    assert users[0].endswith("first task\n") and users[1] == "and now this"
    assert srv.requests[1]["model"] == "other-model"
    found = session.for_cwd(tmp_path, interactive_only=False)
    assert len(found) == 1 and found[0]["meta"]["status"] == "idle"

    assert cli.main(["--resume", "no-such-session", "-p", "x"]) == 2


def test_print_mode_reads_the_task_from_standard_input(tmp_path, monkeypatch, capsys):
    srv = FakeModel([[say("read it")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO("explain this failure:\nTraceback ...\n"))
        assert cli.main(["-p", "-"]) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["-p", "-"]) == 2
    finally:
        srv.close()
    assert first_text(srv.requests[0]).endswith("explain this failure:\nTraceback ...\n")
    assert len(srv.requests) == 1


def test_the_json_stream_opens_with_the_session_and_closes_with_the_result(tmp_path, monkeypatch, capsys):
    srv = FakeModel([[call("bash", 1, command="echo hi")], [say("said hi")], [say("Again.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-c", "-p", "again", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[0]["type"] == "session" and first[0]["schema"] == 2 and first[0]["resumed"] is False
    assert [e["type"] for e in first if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
    assert first[-1]["type"] == "result" and first[-1]["status"] == "done" and first[-1]["summary"] == "said hi"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "Again."
