"""Keep the shipped icon, theme lockups and generated desktop artwork in sync, without image dependencies."""
from __future__ import annotations

from pathlib import Path
import re
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
NS = "{http://www.w3.org/2000/svg}"
PALETTE = ("#FFC42E", "#FF8A2A", "#22C3F3", "#3A78FF", "#FF8A2A",
           "#FF4A4A", "#FF4D8D", "#7A4DFF", "#3A78FF")


def svg(name):
    return ET.parse(ROOT / name).getroot()


def colors(root):
    return tuple(g.find(NS + "stop").get("stop-color") for g in root.iter(NS + "radialGradient"))


def test_readme_references_both_updated_headers_with_a_shared_cache_version():
    readme = (ROOT / "README.md").read_text()
    urls = re.findall(r'(?:srcset|src)="(docs/assets/readme-header-(?:light|dark)\.svg\?v=[^"]+)"', readme)
    assert len(urls) == 2
    assert {url.split("?")[0] for url in urls} == {
        "docs/assets/readme-header-light.svg", "docs/assets/readme-header-dark.svg",
    }
    assert len({url.split("?v=")[1] for url in urls}) == 1
    assert all((ROOT / url.split("?")[0]).is_file() for url in urls)


def test_readme_shows_the_benchmark_chart_after_the_title():
    readme = (ROOT / "README.md").read_text()
    chart = "docs/assets/readme-header-benchmarks.png"
    assert readme.index("\n# Freehand\n") < readme.index(chart) < readme.index("\n## The idea\n")
    assert (ROOT / chart).is_file()
