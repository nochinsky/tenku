"""The context bar in the footer, and how it follows an edited context."""
from __future__ import annotations

import io

import pytest
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from tenku import meter, session, style, ui

P = style.PALETTES["dark"]


def test_the_bar_at_rest():
    rest = meter.footer(0.25, 20, P)
    assert [c.ch for c in rest].count("━") == 20 and "".join(c.ch for c in rest[-4:]) == " 25%"
    fills = [c.fg for c in meter.footer(0.27, 20, P)[:20]]
    assert fills[:5] == [meter.gradient(P, k, 20) for k in range(5)]
    assert set(fills[5:]) == {P["rule"]}
    assert [c.fg for c in meter.footer(0.01, 20, P)[:1]] == [meter.gradient(P, 0, 20)]       # any use shows a cell
    block = meter.bar(52, 10, P, kind="block")
    assert [c.ch for c in block[:5]] == ["█"] * 5 and block[5].ch == "▎" and block[5].bg == P["rule"]
    assert meter.bar_width(70) == 0 and meter.bar_width(110) == 24


def interactive(tmp_path, window: int, used: int):
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                         console=Console(file=io.StringIO(), width=160))
    app.agent.cfg["context_window"] = window
    app.agent.meta["last_context_tokens"] = used
    return app


def test_a_context_edit_by_the_model_moves_the_bar_and_prints_nothing(tmp_path):
    app = interactive(tmp_path, 10_000, 7_800)
    app.observe("transcript_edit", {"when": "mid-turn", "before": 60, "after": 20, "bytes_before": 200_000,
                                    "bytes_after": 40_000, "tokens_before": 7_800, "tokens_after_est": 1_560})
    assert app.c.file.getvalue() == ""
    head, level, tail = app.footer_parts()
    assert head.endswith(" · server effort") and abs(level - 0.156) < 1e-9
    app.agent.meta["last_context_tokens"] = 2_000                                    # the next request's real usage
    assert app.context_level() == 0.2


def test_the_persons_own_edit_is_said_in_the_scrollback(tmp_path):
    app = interactive(tmp_path, 10_000, 7_800)
    app.observe("transcript_edit", {"when": "between turns", "before": 60, "after": 20, "tokens_before": 7_800,
                                    "tokens_after_est": 1_560})
    assert " ◆ You edited the context · 7.8K → ≈1.6K tokens (-80%)" in app.c.file.getvalue()


def test_a_context_edit_that_adds_images_moves_the_bar_by_tokens_not_bytes(tmp_path):
    # a session that put two screenshots into its own context: 13 KB -> 1.2 MB of transcript, but ~5K -> ~8K tokens;
    # the bar used to scale by bytes and jump from 0.5% to 49% of a 1M window
    app = interactive(tmp_path, 1_000_000, 5_232)
    app.observe("transcript_edit", {"when": "mid-turn", "before": 11, "after": 11, "bytes_before": 13_317,
                                    "bytes_after": 1_248_446, "tokens_before": 5_232, "tokens_after_est": 8_280,
                                    "images_before": 0, "images_after": 2})
    assert app.context_level() == pytest.approx(0.00828)
    assert ui.edit_note({"before": 11, "after": 11, "tokens_before": 5_232, "tokens_after_est": 8_280,
                         "images_before": 0, "images_after": 2}) == "5.2K → ≈8.3K tokens (+58%) · +2 images"


def test_a_model_viewing_images_shows_a_view_line(tmp_path):
    app = interactive(tmp_path, 100_000, 5_232)
    printed = []
    app.renderer.c.print = lambda *a, **k: printed.append("".join(str(x) for x in a))
    app.observe("transcript_edit", {"when": "mid-turn", "before": 11, "after": 11, "bytes_before": 13_317,
                                    "bytes_after": 1_248_446, "tokens_before": 5_232, "tokens_after_est": 22_000,
                                    "images_before": 0, "images_after": 2,
                                    "viewed": [{"kb": 420, "w": 1400, "h": 954}, {"kb": 400, "w": 1400, "h": 954}]})
    assert app.context_level() == pytest.approx(0.22)                  # the bar follows
    assert any("◉ Viewed 2 images · 1400×954, 1400×954" in p and "≈+16.8K tokens" in p for p in printed)
    assert not any("edited" in p for p in printed)
