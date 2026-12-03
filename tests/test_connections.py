"""`freehand login <service>` switches the provider of new sessions and keeps each provider's settings to come back to."""
from __future__ import annotations

import pytest

from freehand import connections, session


def test_switching_back_restores_the_providers_earlier_settings(isolated_home):
    session.set_default_provider("anthropic", {"api_key_env": "ANTHROPIC_API_KEY"})
    session.save_setting("model", "claude-opus-5-5")
    session.set_default_provider("openai-responses")
    assert session.read_settings().get("model") != "claude-opus-5-5"
    session.set_default_provider("anthropic", {"api_key_env": "ANTHROPIC_API_KEY"})
    settings = session.read_settings()
    assert settings["provider"] == "anthropic" and settings["model"] == "claude-opus-5-5"
    assert len(settings["connections"]) == 2                     # one profile each, not a new one per switch


def test_malformed_saved_connections_are_refused_and_nothing_is_written(isolated_home):
    session.write_settings({"connections": {"x": "not a profile"}})
    before = session.settings_path().read_bytes()
    with pytest.raises(connections.ConnectionSettingsError):
        session.set_default_provider("anthropic")
    assert session.settings_path().read_bytes() == before
