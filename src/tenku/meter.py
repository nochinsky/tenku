"""The context bar in the footer, and the colours the interface draws with (blends, tints, the shimmer).

The bar sits in the footer, filled with the accent to the share of the window in use."""
from __future__ import annotations

import math
from dataclasses import dataclass

BREATH, SWEEP = 2.6, 3.0                              # seconds: one pulse of the working dot; the shortest light sweep
WHITE = "#ffffff"


def blend(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    x, y = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(u + (v - u) * t):02x}" for u, v in zip(x, y))


def _oklch(c: str) -> tuple[float, float, float]:
    r, g, b = [(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) for v in
               (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))]
    l, m, s = [(x ** (1 / 3)) for x in (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
                                        0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
                                        0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)]
    L, a, bb = (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s, 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
                0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)
    return L, math.hypot(a, bb), math.atan2(bb, a)


def _hex(L: float, C: float, h: float) -> str | None:
    a, b = C * math.cos(h), C * math.sin(h)
    l, m, s = [x ** 3 for x in (L + 0.3963377774 * a + 0.2158037573 * b, L - 0.1055613458 * a - 0.0638541728 * b,
                                L - 0.0894841775 * a - 1.2914855480 * b)]
    rgb = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
           -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)
    if any(v < -1e-4 or v > 1 + 1e-4 for v in rgb):
        return None
    return "#" + "".join(f"{round(255 * (12.92 * v if v <= 0.0031308 else 1.055 * max(v, 0) ** (1 / 2.4) - 0.055)):02x}"
                         for v in (min(max(v, 0.0), 1.0) for v in rgb))


def tint(grey: str, colour: str, t: float, lift: float = 0.0) -> str:
    """From *grey* (its lightness only) to *colour* along that colour's own hue, so every step in between is the same
    colour, only greyer, never drifting toward yellow or blue the way a plain RGB blend does. *lift* moves the far end's
    lightness; chroma is trimmed where the terminal's sRGB cannot show it."""
    t = max(0.0, min(1.0, t))
    l0, (l1, c1, h) = _oklch(grey)[0], _oklch(colour)
    L, C = l0 + (l1 + lift - l0) * t, c1 * t
    while C > 0 and _hex(L, C, h) is None:
        C -= 0.005
    return _hex(L, max(C, 0.0), h) or blend(grey, colour, t)


def shimmer(n: int, secs: float, p: dict[str, str], dark: bool) -> list[str]:
    """Colours for n letters with a band of light sweeping slowly along them: grey letters lit toward white on a dark
    terminal, toward the text colour on a light one. No hue at all, so nothing in between can look muddy."""
    peak = WHITE if dark else p["text"]
    period = max(SWEEP, (n + 8) / 9)                  # about nine letters a second, at least SWEEP seconds a pass
    centre = ((secs % period) / period) * (n + 8) - 4
    out = []
    for i in range(n):
        lit = max(0.0, 1 - abs(i - centre) / 5) ** 1.2
        out.append(blend(p["dim"], peak, 0.9 * lit))
    return out


def is_dark(p: dict[str, str]) -> bool:
    return _oklch(p["text"])[0] > 0.6


KINDS = ("line", "wide", "block")                     # a thin line; a longer thin line; a solid bar in 1/8 cells
PARTS = " ▏▎▍▌▋▊▉█"


def bar_width(columns: int, kind: str = "line") -> int:
    """How many cells the footer's bar gets in a footer this wide (0: no room for a bar)."""
    if columns < 72:
        return 0
    if kind == "wide":
        return 16 if columns < 90 else 24 if columns < 100 else 40 if columns < 140 else 48
    return 12 if columns < 90 else 16 if columns < 100 else 24 if columns < 140 else 32


@dataclass
class Cell:
    ch: str
    fg: str | None = None
    bg: str | None = None
    bold: bool = False

    def style(self) -> str:
        return " ".join(s for s in (f"fg:{self.fg}" if self.fg else "", f"bg:{self.bg}" if self.bg else "",
                                    "bold" if self.bold else "") if s)


def ramp(stops: list[str], t: float) -> str:
    """The colour at t (0..1) along *stops*, which are spread evenly."""
    t = max(0.0, min(1.0, t)) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    return blend(stops[i], stops[i + 1], t - i)


def spectrum(p: dict[str, str]) -> list[str]:
    """The logo's spectrum in this palette, from the stroke's start to its end (drawn in brand.mark only)."""
    return [p[f"s{i}"] for i in range(1, 9)]


def gradient(p: dict[str, str], k: int, n: int) -> str:
    """The fill of cell k of an n-cell bar: the accent, the same in every cell. The logo's spectrum is kept for the
    mark in the welcome; a bar that is on screen all day stays one calm colour."""
    return p["accent"].lower()                            # as blend() writes colours, which is what cells hold


def bar(pct: float, n: int, p: dict[str, str], kind: str = "line") -> list[Cell]:
    """n cells filled to pct percent with the gradient. A line ends on a whole cell; a block bar ends to an eighth of
    a cell, its edge cell split between the fill (foreground of a partial block) and the track (background)."""
    if kind == "block":
        return _block(pct, n, p)
    ke = pct / 100 * n
    ek, fr = min(n - 1, int(ke)), ke - int(ke)
    last = max(ek if fr >= 0.5 or ke >= n else ek - 1, 0 if pct >= 0.5 else -1)   # any use at all shows one cell
    return [Cell("━", gradient(p, k, n) if k <= last else p["rule"]) for k in range(n)]


def _block(pct: float, n: int, p: dict[str, str]) -> list[Cell]:
    ke = max(pct / 100 * n, 1 / 8 if pct > 0.25 else 0.0)  # any use at all shows a sliver
    cells: list[Cell] = []
    for k in range(n):
        fill, track = gradient(p, k, n), p["rule"]
        eighths = round(min(1.0, max(0.0, ke - k)) * 8)
        cells.append(Cell("█", fill) if eighths >= 8 else Cell("█", track) if eighths <= 0
                     else Cell(PARTS[eighths], fill, track))
    return cells


def footer(level: float, n: int, p: dict[str, str], kind: str = "line") -> list[Cell]:
    """The footer's bar at rest, then a space and the percentage."""
    return bar(level * 100, n, p, kind=kind) + [Cell(" ")] + [Cell(ch, p["dim"]) for ch in f"{round(level * 100):>3}%"]
