"""Színsémák (Tokyo Night) és egyszerű színezés: 24 bit → 256 → szín nélkül.

A Tokyo Night színek az eredeti Tokyo Night (MIT) palettájából valók:
https://github.com/tokyo-night/tokyo-night-vscode-theme
"""
from __future__ import annotations

import os
from dataclasses import dataclass

# Név → hex szín
TOKYO_NIGHT = {
    "bg": "#1a1b26",
    "fg": "#c0caf5",
    "dim": "#565f89",
    "blue": "#7aa2f7",
    "cyan": "#7dcfff",
    "purple": "#bb9af7",
    "green": "#9ece6a",
    "red": "#f7768e",
    "orange": "#ff9e64",
    "yellow": "#e0af68",
    "magenta": "#ff007c",
}

TOKYO_NIGHT_DAY = {
    "bg": "#e1e2e7",
    "fg": "#3760bf",
    "dim": "#848cb5",
    "blue": "#2e7de9",
    "cyan": "#007197",
    "purple": "#9854f1",
    "green": "#587539",
    "red": "#f52a65",
    "orange": "#b15c00",
    "yellow": "#8c6c3e",
    "magenta": "#c61b6e",
}

THEMES = {"tokyo-night": TOKYO_NIGHT, "tokyo-night-day": TOKYO_NIGHT_DAY}


@dataclass
class Theme:
    name: str
    colors: dict[str, str]

    def hex(self, token: str) -> str:
        return self.colors.get(token, self.colors["fg"])


def get_theme(name: str | None) -> Theme:
    key = (name or "tokyo-night").strip().lower()
    if key not in THEMES:
        key = "tokyo-night"
    return Theme(name=key, colors=dict(THEMES[key]))


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def hex_to_256(value: str) -> int:
    """Közelítő xterm-256 szín (6×6×6 kocka vagy szürke-skála)."""
    r, g, b = _hex_to_rgb(value)
    if abs(r - g) < 10 and abs(g - b) < 10:
        # szürke-skála: 232..255
        level = (r + g + b) // 3
        if level < 8:
            return 16
        if level > 238:
            return 231
        return 232 + round((level - 8) / 247 * 23)
    r6, g6, b6 = round(r / 255 * 5), round(g / 255 * 5), round(b / 255 * 5)
    return 16 + 36 * r6 + 6 * g6 + b6


def scale_hex(value: str, factor: float) -> str:
    """A hex szín sötétítése: minden csatorna factor-szorosára (0..1)."""
    r, g, b = _hex_to_rgb(value)
    return "#%02x%02x%02x" % (
        round(r * factor),
        round(g * factor),
        round(b * factor),
    )


class Styler:
    """ANSI színezés a kimenethez (NO_COLOR / nem-TTY esetén kikapcsolva)."""

    def __init__(self, theme: Theme | None = None, *, enabled: bool | None = None, truecolor: bool | None = None):
        self.theme = theme or get_theme("tokyo-night")
        if enabled is None:
            enabled = not os.environ.get("NO_COLOR") and os.environ.get("TERM", "") != "dumb"
        self.enabled = bool(enabled)
        if truecolor is None:
            truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
        self.truecolor = bool(truecolor)

    def color_code(self, token: str, *, background: bool = False) -> str:
        hexval = token if token.startswith("#") else self.theme.hex(token)
        if self.truecolor:
            r, g, b = _hex_to_rgb(hexval)
            return f"\x1b[{48 if background else 38};2;{r};{g};{b}m"
        return f"\x1b[{48 if background else 38};5;{hex_to_256(hexval)}m"

    def paint(self, text: str, token: str = "fg", *, bold: bool = False) -> str:
        if not self.enabled or not text:
            return text
        prefix = self.color_code(token) + ("\x1b[1m" if bold else "")
        return prefix + text + "\x1b[0m"

    def prompt(self, text: str, token: str = "blue") -> str:
        return self.paint(text, token, bold=True)
