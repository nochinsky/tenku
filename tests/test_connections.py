"""`tenku connect` switches the model server of new sessions and keeps each server's settings to come back to."""
from __future__ import annotations

import pytest

from tenku import connections, session

A, B = "http://127.0.0.1:8080/v1", "http://gpu-box:8000/v1"


def test_switching_back_restores_the_servers_earlier_settings(isolated_home):
    session.set_server({"api_base": A, "model": "qwen3-coder"})
    session.save_setting("reasoning_effort", "high")
    session.set_server({"api_base": B, "model": "devstral"})
    settings = session.read_settings()
    assert settings["api_base"] == B and settings["model"] == "devstral" and settings.get("reasoning_effort") is None
    session.set_server({"api_base": A})
    settings = session.read_settings()
    assert settings["api_base"] == A and settings["model"] == "qwen3-coder" and settings["reasoning_effort"] == "high"
    assert len(settings["connections"]) == 2                     # one profile each, not a new one per switch


def test_a_server_is_known_by_its_address_and_key_variable(isolated_home):
    session.set_server({"api_base": A + "/", "model": "m"})
    session.set_server({"api_base": A, "api_key_env": "OTHER_KEY"})
    session.set_server({"api_base": A})
    settings = session.read_settings()
    assert len(settings["connections"]) == 2 and settings["model"] == "m"
    assert connections.label({"api_base": B}) == "gpu-box:8000"


def test_a_provider_saved_by_an_older_tenku_is_dropped_on_switch(isolated_home):
    session.write_settings({"provider": "anthropic", "api_base": A, "model": "m"})
    session.set_server({"api_base": B})
    assert "provider" not in session.read_settings()


def test_malformed_saved_connections_are_refused_and_nothing_is_written(isolated_home):
    session.write_settings({"connections": {"x": "not a profile"}})
    before = session.settings_path().read_bytes()
    with pytest.raises(connections.ConnectionSettingsError):
        session.set_server({"api_base": B})
    assert session.settings_path().read_bytes() == before
