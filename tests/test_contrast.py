"""Words reach 4.5:1 on what is behind them (WCAG 1.4.3), whatever the theme
and accent.

Measured 2026-12-06: white on the orange, green and cyan accents read at
about 2:1 (buttons, the picked filter, selected tabs and rows); accent-coloured
words at 3.4:1; the light theme's green / amber / blue words at 2.8-3.6:1;
"faint" words (sidebar counts, the empty-list hint) at 2.3-2.6:1.
"""
import os
import re

from gui2 import palette as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BEHIND = ("bg", "surface", "surface2", "card", "card_hover")


def test_every_theme_and_accent_reads():
    bad = []
    try:
        for theme in ("dark", "light"):
            P.set_theme(theme)
            for accent in P.ACCENTS:
                P.set_accent(accent)
                c = P.COLORS
                pairs = [("on_accent/accent_fill", c["on_accent"], c["accent_fill"]),
                         ("on_accent/accent_fill2", c["on_accent"], c["accent_fill2"]),
                         ("on_error/error_fill", c["on_error"], c["error_fill"]),
                         ("on_error/error_fill2", c["on_error"], c["error_fill2"])]
                for key in ("text", "muted", "accent_text", "success", "warning", "info"):
                    pairs += [(f"{key}/{b}", c[key], c[b]) for b in BEHIND]
                bad += [f"{theme} {accent} {n} {P.contrast(a, b):.2f}"
                        for n, a, b in pairs if P.contrast(a, b) < 4.5]
    finally:
        P.set_theme("dark"); P.set_accent("purple")
    assert bad == []


def test_no_white_or_faint_words_are_left():
    white, faint = [], []
    for d, _, files in os.walk(os.path.join(ROOT, "gui2")):
        for f in files:
            if not f.endswith(".py"):
                continue
            p = os.path.join(d, f)
            for n, line in enumerate(open(p, encoding="utf-8"), 1):
                if re.search(r"\bcolor: ?white", line):
                    white.append(f"{f}:{n}")
                if re.search(r"(?<![-\w])color: ?\{(COLORS|c|palette\.COLORS)\['faint'\]\}", line) \
                        and "disabled" not in line and "border-color" not in line:
                    faint.append(f"{f}:{n}")
    assert white == [] and faint == [], (white, faint)
