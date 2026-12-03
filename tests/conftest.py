import os
import warnings

import pytest


def pytest_addoption(parser):
    parser.addoption("--require-browser", action="store_true", help="Fail instead of skipping missing browser tests")


def pytest_sessionstart(session):
    # A shell without job control starts a background job (`pytest &`) with SIGINT ignored, and every process the
    # tests start would inherit that: the tests that interrupt one would then wait for an exit that never comes.
    import signal
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    if session.config.getoption("--require-browser"):
        from test_web_e2e import _find_chrome
        if not _find_chrome():
            raise pytest.UsageError("UI tests require Chrome/Chromium. Install it or set TENKU_CHROME.")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    directory = os.environ.get("TENKU_UI_ARTIFACTS")
    if report.failed and directory:
        from test_web_e2e import CDPPage
        for index, page in enumerate(CDPPage.live):
            try:
                page.capture_failure(directory, f"{item.nodeid}-{index}")
            except Exception as error:
                warnings.warn(f"Could not capture UI failure artifacts: {type(error).__name__}")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never read or write the real ~/.tenku (a real sign-in must not reach the fake servers)."""
    home = tmp_path / "tenku-home"
    monkeypatch.setenv("TENKU_HOME", str(home))
    monkeypatch.delenv("TENKU_AUTH_BASE", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)      # tests talk to fake servers only
    # naming a session takes a model call of its own, which scripted fake servers do not expect; tests of it turn it on
    monkeypatch.setattr("tenku.session.auto_titles", lambda: False)
    # nor a model list fetched ahead of a picker (the tests of it turn it on); each test starts with none kept
    monkeypatch.setattr("tenku.ui.WARM", False)
    monkeypatch.setattr("tenku.ui._models_seen", {})
    return home
