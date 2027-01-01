"""HyperFetch v2 theme — one source of truth for colours + the app stylesheet.

Deliberately NOT `from gui.theme import *`: that pattern caused stale-colour
bugs in v1 (module-level copies didn't track theme switches). Here the colours
live in one dict and the stylesheet is built from it, so there is nothing to go
stale. Custom-painted widgets import COLORS and read it at paint time.
"""

# Accent options offered in Settings → Appearance (key -> hex).
ACCENTS = {
    "purple": "#7c5cff",
    "blue":   "#3b82f6",
    "cyan":   "#06b6d4",
    "green":  "#22c55e",
    "orange": "#f59e0b",
    "red":    "#ef4444",
    "pink":   "#ec4899",
}

# Two base palettes; set_theme() swaps the active one (accent kept). COLORS is the
# live dict everything reads — qss() and inline styles. Theme is applied at
# startup before the UI is built, so every read picks up the right palette.
DARK = {
    "bg":        "#12141c",   # app background (soft charcoal, not pure black)
    "surface":   "#191c25",   # sidebar / panels
    "surface2":  "#20242f",   # cards, inputs
    "card":      "#191c25",   # download card
    "card_hover":"#232733",
    "border":    "#2a2f3b",
    "border2":   "#353b48",
    "text":      "#f1f5f9",
    "muted":     "#8b97ad",
    "faint":     "#5b6678",
    "accent":    "#7c5cff",
    "accent2":   "#9277ff",
    "success":   "#22c55e",
    "warning":   "#f59e0b",
    "error":     "#ef4444",
    "info":      "#38bdf8",
}
LIGHT = {
    "bg":        "#f4f6fb",   # app background (soft gray-blue)
    "surface":   "#ffffff",   # sidebar / panels
    "surface2":  "#eef1f7",   # cards, inputs
    "card":      "#ffffff",   # download card
    "card_hover":"#f1f4fa",
    "border":    "#e4e8f1",
    "border2":   "#d3d9e6",
    "text":      "#0f1729",
    "muted":     "#5b6678",
    "faint":     "#98a2b3",
    "accent":    "#7c5cff",
    "accent2":   "#9277ff",
    # darker than the dark theme's: as text they reach 4.5:1 on every light
    # background (#16a34a / #d97706 / #0284c7 read at 2.8-3.6:1, 2026-12-06)
    "success":   "#147a3a",
    "warning":   "#a84f08",
    "error":     "#dc2626",
    "info":      "#0369a1",
}
COLORS = dict(DARK)
_THEME = "dark"
_HC = False          # a Windows contrast theme is on: its colours, not ours
# the accent the user picked (an ACCENTS key): a contrast theme paints its own,
# and a save that looked the pick up by the painted colour wrote "purple" (B35)
_CHOSEN = "purple"

# ---- design tokens (use instead of scattered magic numbers) ----
RADIUS_SM, RADIUS_MD, RADIUS_LG = 6, 9, 12          # corner rounding scale
SPACE_XS, SPACE_SM, SPACE_MD, SPACE_LG, SPACE_XL = 2, 4, 8, 12, 16   # layout spacing
DIALOG_MARGIN = (22, 20, 22, 18)                    # L, T, R, B — standard dialog padding


def _system_is_light():
    """Best-effort Windows light/dark detection for the 'System' theme."""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
        return bool(val)
    except Exception:
        return False


def high_contrast():
    """The colours of the Windows contrast theme in use, or None when none is.
    Read as the theme is set (start, Settings, a theme switch); a contrast
    theme turned on while the app runs takes hold at its next theme change."""
    import sys
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class HIGHCONTRASTW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPWSTR)]
        hc = HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(hc)
        u = ctypes.windll.user32
        if not u.SystemParametersInfoW(0x0042, hc.cbSize, ctypes.byref(hc), 0):   # SPI_GETHIGHCONTRAST
            return None
        if not hc.dwFlags & 1:                                                    # HCF_HIGHCONTRASTON
            return None

        def col(i):
            v = u.GetSysColor(i)                                                  # 0x00BBGGRR
            return "#%02x%02x%02x" % (v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF)
        return {"window": col(5), "text": col(8), "highlight": col(13),
                "highlight_text": col(14), "gray": col(17), "link": col(26)}
    except Exception:
        return None


def _use_high_contrast(hc):
    """Windows' contrast themes are for people who need THEIR colours: the app's
    own palette, accent and shades went over them (2026-12-06)."""
    c = COLORS
    for k in ("bg", "surface", "surface2", "card", "card_hover"):
        c[k] = hc["window"]
    for k in ("text", "muted", "border", "border2", "success", "warning", "error", "info"):
        c[k] = hc["text"]
    c["faint"] = hc["gray"]
    c["accent"] = c["accent2"] = c["accent_fill"] = c["accent_fill2"] = hc["highlight"]
    c["error_fill"] = c["error_fill2"] = hc["highlight"]
    c["on_accent"] = c["on_error"] = hc["highlight_text"]
    c["accent_text"] = hc["link"]


def set_theme(name):
    """Swap the active palette to 'dark' / 'light' (or resolve 'system'). Keeps
    the current accent. Widgets bake colours into inline styles as they are
    built, so a live switch builds the window again (DownloadAppV2._reskin)."""
    global _THEME, _HC
    was_hc = _HC
    if name == "system":
        name = "light" if _system_is_light() else "dark"
    hc = high_contrast()
    _HC = hc is not None
    if hc:                              # light or dark by the contrast theme's own window
        name = "light" if _lum(hc["window"]) > 0.5 else "dark"
    _THEME = "light" if name == "light" else "dark"
    base = LIGHT if _THEME == "light" else DARK
    # the accent carries over - not the contrast theme's highlight once it is off
    acc, acc2 = (None, None) if was_hc else (COLORS.get("accent"), COLORS.get("accent2"))
    COLORS.clear()
    COLORS.update(base)
    if acc:
        COLORS["accent"], COLORS["accent2"] = acc, acc2
    _derive()
    if hc:
        _use_high_contrast(hc)
    return _THEME


def active_theme():
    return _THEME


def chosen_accent():
    """The accent the user picked, whatever is painted now (B35)."""
    return _CHOSEN


def set_accent(key_or_hex):
    """Set the accent colour by ACCENTS key (e.g. 'green') or a raw hex."""
    global _CHOSEN
    key = (key_or_hex if key_or_hex in ACCENTS
           else next((k for k, v in ACCENTS.items() if v == key_or_hex), None))
    if key:
        _CHOSEN = key                   # kept under a contrast theme too
    if _HC:
        return COLORS["accent"]         # the contrast theme's highlight stays
    hexv = ACCENTS.get(key_or_hex, key_or_hex)
    if not (isinstance(hexv, str) and hexv.startswith("#")):
        hexv = ACCENTS["purple"]
    COLORS["accent"] = hexv
    # a slightly lighter sibling for gradients
    COLORS["accent2"] = _lighten(hexv, 0.15)
    _derive()
    try:
        from gui import theme as _gtheme
        _gtheme.ACCENT = hexv
        _gtheme.ACCENT_2 = COLORS["accent2"]
    except Exception:
        pass
    return hexv


# ---------------------------------------------------------------- contrast
# Words must reach 4.5:1 on what is behind them (WCAG 1.4.3). The accent can be
# any of seven colours: white on orange, green or cyan read at about 2:1, and
# accent-coloured words at 3.4:1 (2026-12-06). These keys are worked out from
# the theme and the accent, so every place that puts words on a colour, or a
# colour on words, uses the same rule.
_WHITE, _DARK_TEXT = "#ffffff", "#0f1729"


def _lum(h):
    r, g, b = (int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    """WCAG contrast ratio of two #rrggbb colours."""
    x, y = sorted((_lum(a), _lum(b)))
    return (y + 0.05) / (x + 0.05)


def _mix(h, toward, amt):
    a = [int(h.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    t = [int(toward.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * amt) for x, y in zip(a, t))


def _readable(fg, backgrounds, toward):
    """`fg`, moved toward `toward` only as far as 4.5:1 on every background needs."""
    for i in range(41):
        c = _mix(fg, toward, i / 40)
        if min(contrast(c, b) for b in backgrounds) >= 4.5:
            return c
    return toward


def _fill(bg, white=False):
    """(fill, words) for words on `bg`: white or dark, whichever reads better;
    when neither reaches 4.5:1 - or white is wanted (a red Delete) and does
    not - the fill darkens until white does."""
    words = _WHITE if white else max((_WHITE, _DARK_TEXT), key=lambda t: contrast(t, bg))
    if contrast(words, bg) >= 4.5:
        return bg, words
    for i in range(1, 41):
        c = _mix(bg, "#000000", i / 80)
        if contrast(_WHITE, c) >= 4.5:
            return c, _WHITE
    return "#000000", _WHITE


def _derive():
    c = COLORS
    behind = [c[k] for k in ("bg", "surface", "surface2", "card", "card_hover")]
    c["accent_text"] = _readable(c["accent"], behind, c["text"])
    c["accent_fill"], c["on_accent"] = _fill(c["accent"])
    # the other end of a gradient, or a hover: further from the words, never nearer
    away = "#000000" if c["on_accent"] == _WHITE else "#ffffff"
    c["accent_fill2"] = _mix(c["accent_fill"], away, 0.08)
    c["error_fill"], c["on_error"] = _fill(c["error"], white=True)
    c["error_fill2"] = _mix(c["error_fill"], "#000000" if c["on_error"] == _WHITE else "#ffffff", 0.08)


def _lighten(hex_color, amt):
    try:
        h = hex_color.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        r = min(255, int(r + (255 - r) * amt))
        g = min(255, int(g + (255 - g) * amt))
        b = min(255, int(b + (255 - b) * amt))
        return f"#{r:02x}{g:02x}{b:02x}"
    except (ValueError, IndexError):
        return hex_color


_derive()

# ---------------------------------------------------------------- font scale
# Settings -> Appearance -> Font Size. Qt stylesheet font-size ALWAYS beats
# QApplication.setFont(), and this UI pins a size on most widgets, so the
# setting did nothing on its own. Every size is now routed through fpx(), which
# multiplies by this scale. Set it BEFORE any widget is constructed — inline
# styles bake their size in at construction, exactly like the theme colours do.
FONT_SCALE = 1.0
FONT_SIZES = {"Small": 0.85, "Medium": 1.0, "Large": 1.2}


def windows_text_scale():
    """Windows Settings -> Accessibility -> Text size, 100-225 %. Qt does not
    follow it, and every size here is pinned in px: the app's words stayed
    small however large the user asked Windows to make them (2026-12-06)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as k:
            v, _ = winreg.QueryValueEx(k, "TextScaleFactor")
        return max(1.0, min(2.25, int(v) / 100))
    except Exception:
        return 1.0


def animations_on():
    """Windows Settings -> Accessibility -> Visual effects -> Animation effects
    (SPI_GETCLIENTAREAANIMATION). Off is asked for by people whom motion
    makes ill or distracts; the window slid, faded and threw confetti anyway
    (2026-12-06)."""
    import sys
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        on = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0):
            return bool(on.value)
    except Exception:
        pass
    return True


def motion(ms):
    """An animation's length: `ms`, or 0 - straight to where it ends - when
    Windows' Animation effects is off. Read as each animation is made."""
    return ms if animations_on() else 0


def set_font_scale(name):
    """Apply a Font Size setting name ('Small'/'Medium'/'Large'), times the
    Windows text size."""
    global FONT_SCALE
    FONT_SCALE = FONT_SIZES.get(name, 1.0) * windows_text_scale()
    return FONT_SCALE


def fpx(px):
    """A scaled 'Npx' font-size string. Never drops below 8px — below that the
    UI stops being readable rather than merely small."""
    return f"{max(8, round(px * FONT_SCALE))}px"


def qss():
    """The application stylesheet, built from the active palette."""
    from utils import resource_path
    c = COLORS
    _COMBO_ARROW = resource_path("assets", "icons", "combo-arrow.svg").replace("\\", "/")
    return f"""
* {{
    font-family: 'Segoe UI Variable Display', 'Segoe UI', 'Inter';
    font-size: {fpx(13)};
    color: {c['text']};
}}
QWidget#root {{ background: {c['bg']}; }}

/* ---------- sidebar ---------- */
QFrame#sidebar {{ background: {c['surface']}; border: none; border-right: 1px solid {c['border']}; }}
QWidget#mainPane {{ background: {c['bg']}; }}
/* Every QScrollArea's inner content is transparent so it shows the container's
   themed background instead of the Qt palette default (which rendered as a light
   panel in dark mode — the download list, settings pages, drawer tabs, etc.).
   Cards/panels inside keep their own bg via #panel / #card selectors. */
QWidget#listInner {{ background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

QLabel#brand {{ font-size: {fpx(18)}; font-weight: 800; }}
QLabel#sectionTitle {{ color: {c['muted']}; font-size: {fpx(11)}; font-weight: 800; letter-spacing: 1px; }}

/* nav buttons (one real button per row — no paint delegate) */
QPushButton#navItem {{
    background: transparent; border: none; border-radius: 9px;
    padding: 9px 12px; text-align: left; color: {c['muted']}; font-weight: 600;
}}
QPushButton#navItem:hover {{ background: {c['surface2']}; color: {c['text']}; }}
QPushButton#navItem:checked {{ background: {c['surface2']}; color: {c['text']}; }}

/* ---------- buttons ---------- */
QPushButton {{
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 9px;
    padding: 8px 14px; font-weight: 600; color: {c['text']};
}}
QPushButton:hover {{ background: {c['card_hover']}; border-color: {c['border2']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['surface']}; }}

QPushButton#primary {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {c['accent_fill']}, stop:1 {c['accent_fill2']});
    border: none; color: {c['on_accent']}; padding: 11px 18px; font-weight: 700; font-size: {fpx(14)};
}}
QPushButton#primary:hover {{ background: {c['accent_fill2']}; }}
/* The plain :disabled rule above loses to #primary's own colours, so a main
   button that could not be pressed looked as if it could. */
QPushButton#primary:disabled {{ background: {c['surface2']}; color: {c['muted']}; }}
QPushButton#ghost {{ background: transparent; border: none; color: {c['muted']}; padding: 8px 10px; }}
QPushButton#ghost:hover {{ color: {c['text']}; }}
QPushButton#iconbtn {{ background: transparent; border: none; border-radius: 8px; padding: 6px; color: {c['muted']}; }}
QPushButton#iconbtn:hover {{ background: {c['surface2']}; color: {c['text']}; }}

/* filter pills */
QPushButton#pill {{
    background: transparent; border: 1px solid {c['border']}; border-radius: 15px;
    padding: 6px 16px; color: {c['muted']}; font-weight: 600;
}}
QPushButton#pill:hover {{ color: {c['text']}; border-color: {c['border2']}; }}
QPushButton#pill:checked {{ background: {c['accent_fill']}; border-color: {c['accent_fill']}; color: {c['on_accent']}; }}

/* Keyboard focus, seen (2026-12-06): a focused button, pill or checkbox looked
   exactly like the rest. The ring is the text colour - it stands out on the
   background and on every accent. Borderless buttons keep a clear border so
   the ring does not move what is inside. Main-window buttons take no focus
   from a click (_build_ui), so the ring is the keyboard's. */
QPushButton#primary {{ border: 2px solid transparent; padding: 9px 16px; }}
QPushButton#ghost {{ border: 1px solid transparent; padding: 7px 9px; }}
QPushButton#iconbtn {{ border: 1px solid transparent; padding: 5px; }}
QPushButton#navItem {{ border: 1px solid transparent; padding: 8px 11px; }}
QPushButton:focus, QToolButton:focus {{ border: 1px solid {c['text']}; }}
QPushButton#primary:focus {{ border: 2px solid {c['text']}; }}
QPushButton#ghost:focus, QPushButton#iconbtn:focus, QPushButton#navItem:focus,
QPushButton#pill:focus {{ border-color: {c['text']}; }}
QCheckBox::indicator:focus {{ border-color: {c['text']}; }}

/* ---------- inputs ---------- */
QLineEdit, QPlainTextEdit#linkBox, QComboBox, QSpinBox, QTimeEdit, QDateTimeEdit {{
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 9px;
    padding: 9px 12px; selection-background-color: {c['accent_fill']}; selection-color: {c['on_accent']}; color: {c['text']};
}}
QLineEdit:focus, QPlainTextEdit#linkBox:focus, QComboBox:focus, QSpinBox:focus, QTimeEdit:focus, QDateTimeEdit:focus {{ border-color: {c['accent']}; }}
/* Without this a disabled field looked exactly like a live one — the Web
   Client page greys its credentials out while the client is switched off, and
   nothing on screen said so. QPushButton already had its disabled state. */
QLineEdit:disabled, QPlainTextEdit#linkBox:disabled, QComboBox:disabled, QSpinBox:disabled, QTimeEdit:disabled, QDateTimeEdit:disabled {{
    background: {c['surface']}; color: {c['faint']}; border-color: {c['surface2']};
}}
QComboBox::drop-down {{ border: none; width: 26px; }}
/* Styling the box drops the native arrow, and people did not see it was a
   list (2026-12-06). One grey (3.5:1 on both themes' inputs): QSS takes a file. */
QComboBox::down-arrow {{ image: url({_COMBO_ARROW}); width: 14px; height: 14px; margin-right: 8px; }}
QComboBox QAbstractItemView {{
    background: {c['surface2']}; border: 1px solid {c['border']};
    selection-background-color: {c['accent_fill']}; selection-color: {c['on_accent']}; outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button {{ width: 18px; background: {c['surface']}; border: none; }}

/* ---------- dialogs ---------- */
QDialog {{ background: {c['bg']}; }}
QLabel#dlgTitle {{ font-size: {fpx(17)}; font-weight: 800; }}
QLabel#fieldLabel {{ color: {c['muted']}; font-weight: 700; font-size: {fpx(12)}; background: transparent; }}

/* ---------- tabs ---------- */
QTabWidget::pane {{ border: none; top: -1px; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: {c['surface2']}; color: {c['muted']}; border: 1px solid {c['border']};
    padding: 9px 22px; margin-right: 6px; border-radius: 9px; font-weight: 700;
}}
QTabBar::tab:selected {{ background: {c['accent_fill']}; color: {c['on_accent']}; border-color: {c['accent_fill']}; }}
QTabBar::tab:hover:!selected {{ color: {c['text']}; }}

/* ---------- checkbox / toggle ---------- */
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {c['border2']}; background: {c['surface2']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
QCheckBox::indicator:indeterminate {{ background: {c['surface2']}; border: 2px solid {c['accent']}; }}

/* ---------- group cards in settings/dialogs ---------- */
QFrame#panel {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 10px; }}

/* ---------- cards ---------- */
QFrame#card {{ background: {c['card']}; border: 1px solid {c['border']}; border-radius: 12px; }}
QFrame#card:hover {{ background: {c['card_hover']}; border-color: {c['border2']}; }}
QFrame#statsCard {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 12px; }}

/* ---------- progress ---------- */
QProgressBar {{ background: {c['surface2']}; border: none; border-radius: 4px; max-height: 6px; text-align: center; color: transparent; }}
QProgressBar::chunk {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {c['accent']}, stop:1 {c['accent2']});
    border-radius: 4px;
}}

/* ---------- scrollbars ---------- */
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['border2']}; border-radius: 5px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c['accent']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QToolTip {{ background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}

/* ---------- tables (History) ---------- */
QTableWidget, QTableView {{
    background: {c['surface']}; alternate-background-color: {c['surface2']};
    color: {c['text']}; border: 1px solid {c['border']}; border-radius: 10px;
    gridline-color: {c['border']}; outline: none;
}}
QTableWidget::item, QTableView::item {{ padding: 6px 8px; border: none; }}
QTableWidget::item:selected, QTableView::item:selected {{ background: {c['accent_fill']}; color: {c['on_accent']}; }}
QHeaderView::section {{
    background: {c['bg']}; color: {c['muted']}; border: none;
    border-bottom: 1px solid {c['border']}; padding: 7px 8px; font-weight: 700;
}}
QTableCornerButton::section {{ background: {c['bg']}; border: none; }}
"""
