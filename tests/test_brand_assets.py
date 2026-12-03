"""The README's benchmark chart ships with the repository and sits under the title."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_shows_the_benchmark_chart_after_the_title():
    readme = (ROOT / "README.md").read_text()
    chart = "docs/assets/readme-header-benchmarks.png"
    assert readme.index("\n# Tenku\n") < readme.index(chart) < readme.index("\n## The idea\n")
    assert (ROOT / chart).is_file()
