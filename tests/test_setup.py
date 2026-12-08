"""Getting set up and scripting: settings that cannot be read, credentials (none, saved keys), headless sessions."""
from __future__ import annotations

import io
import json
import stat
import sys

import pytest

from fakes import FakeResponses, call, say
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


# ---- credentials --------------------------------------------------------------------------------------------------- #
def test_print_mode_without_credentials_says_how_to_get_them_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "say hi"]) == 2
    err = capsys.readouterr().err
    assert "tenku login " in err and "tenku login openai" in err and "tenku login anthropic" in err
    assert cli.main(["--provider", "anthropic", "-p", "say hi"]) == 2
    assert "tenku login anthropic" in capsys.readouterr().err
    assert not list(session.sessions_dir().iterdir())                         # no session is left behind


def test_only_the_kept_services_are_presets_and_an_old_gateway_setting_is_ignored(isolated_home, tmp_path, capsys):
    kept = {"openai", "anthropic", "openrouter", "gemini", "llamacpp"}
    assert set(cli.KEY_SERVICES) == kept and set(session.SERVICES) == kept
    with pytest.raises(SystemExit):
        cli.main(["login", "deepseek"])
    assert "invalid choice" in capsys.readouterr().err
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY"})
    session.save_setting("provider", "anthropic")
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": "claude-opus-5-5"})
    assert cfg["provider"] == "anthropic" and cfg["api_base"] == providers.get("anthropic").api_base
    assert "gateway" not in cfg and "accounts" not in cfg


def test_a_local_server_needs_no_credentials():
    assert session.credentials_problem({"provider": "openai-responses", "api_base": "http://127.0.0.1:4000/v1"}) is None
    assert session.credentials_problem({"provider": "openai-chat", "api_base": "http://127.0.0.1:11434/v1"}) is None
    assert session.credentials_problem({"provider": "openai-responses", "auth": "none"}) is None
    assert "tenku login" in session.credentials_problem({"provider": "openai-responses"})


def test_a_saved_api_key_signs_requests_and_is_never_printed(tmp_path, monkeypatch, capsys, isolated_home):
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-saved-key\n"))
    assert cli.main(["login", "openai"]) == 0
    assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
    assert providers.api_key("OPENAI_API_KEY") == "sk-saved-key"
    assert session.credentials_problem({"provider": "openai-responses"}) is None
    assert cli.main(["status"]) == 0
    out = capsys.readouterr()
    assert "API key OPENAI_API_KEY: saved" in out.out and "sk-saved-key" not in out.out + out.err

    srv = FakeResponses([[say("hi")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[0]["Authorization"] == "Bearer sk-saved-key"
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")                   # the environment comes first
        assert cli.main(["-p", "say hi"]) == 0
        assert srv.headers[1]["Authorization"] == "Bearer sk-from-env"
    finally:
        srv.close()

    assert cli.main(["logout", "openai"]) == 0 and "Removed" in capsys.readouterr().out
    assert auth.Store().api_keys() == {}


def test_the_only_credential_decides_the_provider_of_new_sessions(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    session.save_setting("model", "gpt-6-astra")                              # set for the provider before it
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-ant-saved\n"))
    assert cli.main(["login", "anthropic"]) == 0
    assert "New sessions use Anthropic" in capsys.readouterr().out
    settings = session.load_settings()
    assert settings["provider"] == "anthropic" and "model" not in settings
    assert settings["connections"]["current"]["config"]["model"] == "gpt-6-astra"
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "anthropic" and cfg["model"] == "claude-opus-5-5"

    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-openai\n"))             # a second one changes nothing by itself
    assert cli.main(["login", "openai"]) == 0
    assert session.load_settings()["provider"] == "anthropic" and "--default" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-openai\n"))
    assert cli.main(["login", "openai", "--default"]) == 0
    assert session.load_settings()["provider"] == "openai-responses"


def test_a_key_for_another_service_is_saved_under_the_name_config_json_uses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("gw-key\n"))
    assert cli.main(["login", "--key-env", "GATEWAY_API_KEY"]) == 0
    assert providers.api_key("GATEWAY_API_KEY") == "gw-key"
    assert '"api_key_env": "GATEWAY_API_KEY"' in capsys.readouterr().out
    assert cli.main(["logout", "--key-env", "GATEWAY_API_KEY"]) == 0 and providers.api_key("GATEWAY_API_KEY") is None


def test_a_message_without_credentials_is_kept_in_the_input_and_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-about-to-go")              # so the session starts at the input
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    auth.Store().set_api_key("OPENAI_API_KEY", None)
    drv.send("hello there\r")
    wait_until(lambda: drv.app.asking == "Set up Tenku", what="the ways to sign in")
    drv.send("\x1b")                                                          # not now
    wait_until(lambda: drv.app.prompt.app.is_running and drv.app.prompt.buffer.text == "hello there",
               what="the message back in the input")
    assert not drv.app.busy and drv.app.prefill == "" and drv.app.turns_started == 0
    assert "Nothing to sign requests with yet: /login brings the choices back." in drv.out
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
    srv = FakeResponses([[say("first done")], [say("The second answer.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task"]) == 0
        assert cli.main(["-c", "--model", "other-model", "-p", "and now this"]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out == "first done\nThe second answer.\n"
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert users[0].endswith("first task\n") and users[1] == "and now this"
    assert srv.requests[1]["model"] == "other-model"
    found = session.for_cwd(tmp_path, interactive_only=False)
    assert len(found) == 1 and found[0]["meta"]["status"] == "idle"

    assert cli.main(["--resume", "no-such-session", "-p", "x"]) == 2


def test_print_mode_reads_the_task_from_standard_input(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("read it")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO("explain this failure:\nTraceback ...\n"))
        assert cli.main(["-p", "-"]) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["-p", "-"]) == 2
    finally:
        srv.close()
    assert srv.requests[0]["input"][0]["content"][0]["text"].endswith("explain this failure:\nTraceback ...\n")
    assert len(srv.requests) == 1


def test_the_json_stream_opens_with_the_session_and_closes_with_the_result(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("said hi")], [say("Again.")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-c", "-p", "again", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[0]["type"] == "session" and first[0]["schema"] == 1 and first[0]["resumed"] is False
    assert [e["type"] for e in first if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
    assert first[-1]["type"] == "result" and first[-1]["status"] == "done" and first[-1]["summary"] == "said hi"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "Again."


def test_signing_in_over_ssh_says_how_the_browser_gets_back_and_opens_none(monkeypatch, capsys):
    # The sign-in ends at 127.0.0.1 on the machine Tenku runs on; a browser on another computer cannot reach it.
    from tenku.runtime import auth
    seen = {}

    def fake_login(store, **kw):
        seen.update(kw)
        raise auth.AuthError("stopped by the test")
    monkeypatch.setattr(auth, "login", fake_login)
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.3 22")
    assert cli.main(["login"]) == 1
    err = capsys.readouterr().err
    assert "ssh -L 1455:127.0.0.1:1455" in err
    opened = []
    seen["open_browser"]("https://example.invalid/") if seen["open_browser"] else opened.append(1)
    assert not opened                                    # nothing tries to open a browser on the remote machine
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.delenv("SSH_TTY", raising=False)
    assert cli.remote_sign_in() is None or "container" in cli.remote_sign_in()
