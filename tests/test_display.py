"""How usage, reasoning summaries and context edits are shown."""
from __future__ import annotations

import io

import pytest
from rich.console import Console

from fakes import load_runtime
from tenku import ui


def test_usage_is_counted_in_tokens_and_nothing_is_priced(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    agent.account({"usage": {"input_tokens": 100_000, "output_tokens": 2_000,
                             "input_tokens_details": {"cached_tokens": 80_000, "cache_write_tokens": 15_000}}})
    m = agent.meta
    assert (m["input_tokens"], m["cached_tokens"], m["cache_write_tokens"], m["output_tokens"]) == (
        100_000, 80_000, 15_000, 2_000)
    assert not [k for k in m if "cost" in k]
    assert "$" not in ui.status_text(agent) and "$" not in agent.status_line()


def summary_events(text):
    yield "response.reasoning_summary_part.added", {}
    for i in range(0, len(text), 7):
        yield "response.reasoning_summary_text.delta", {"delta": text[i:i + 7]}
    yield "response.reasoning_summary_part.done", {}
    yield "response.output_item.done", {"item": {"type": "reasoning"}}


@pytest.mark.parametrize("mode, title, body", [("titles", True, False), ("full", True, True), ("off", False, False)])
def test_reasoning_summaries_by_mode(mode, title, body):
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=120), thinking=mode)
    for event, data in summary_events("**Exploring project requirements**\n\nI need to check Python 3.9 support."):
        r("stream", {"event": event, "data": data})
        if event.endswith("part.done"):
            assert buf.getvalue() == "" and r.title == "Exploring project requirements"   # in the activity line
    out = buf.getvalue()
    assert ("◇ Explored project requirements" in out) == title
    assert ("I need to check Python 3.9 support." in out) == body
    assert "**" not in out


def test_a_summary_without_a_title_shows_its_first_line():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=120), thinking="titles")
    for event, data in summary_events("Checking the tests first.\nThen the server."):
        r("stream", {"event": event, "data": data})
    assert "◇ Checked the tests first." in buf.getvalue() and "Then the server" not in buf.getvalue()


@pytest.mark.parametrize("title, done", [
    ("Clarifying terminal-bench4", "Clarified terminal-bench4"), ("Planning the fix", "Planned the fix"),
    ("Exploring caching options", "Explored caching options"), ("Reading and writing files", "Read and wrote files"),
    ("Rethinking the approach", "Rethought the approach"), ("Playing it safe", "Played it safe"),
    ("Agreeing on names", "Agreed on names"), ("Pricing details", "Pricing details"), ("Next steps", "Next steps"),
])
def test_finished_reasoning_titles_are_put_in_the_past_tense(title, done):
    assert ui.past_tense(title) == done


def test_an_interrupted_reasoning_step_keeps_its_title():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=120))
    r("stream", {"event": "response.reasoning_summary_text.delta", "data": {"delta": "**Checking the server**"}})
    r.interrupted()
    assert "◇ Checking the server" in buf.getvalue()


def test_context_edit_notice_reports_the_size_change():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=120))
    r("transcript_edit", {"when": "mid-turn", "before": 61, "after": 61, "bytes_before": 186_000, "bytes_after": 42_000,
                          "tokens_before": 48_200, "tokens_after_est": 10_884})
    assert " ◆ The model edited its own context · 48.2K → ≈10.9K tokens (-77%)" in buf.getvalue()
