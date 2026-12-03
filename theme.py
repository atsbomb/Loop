"""Light / dark theme: the application palette plus the colors the hand-painted widgets use.

Painted widgets (timelines, icons) read their colors from `cur` at paint time, so changing the theme
only needs `set_theme(name)`, a new application palette (`palette(name)`) and a repaint.
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette

_c = QColor

LIGHT = dict(
    # ---- timelines
    tl_bg=_c("#e2e2e2"), track=_c("#fafafa"), track_empty=_c("#cfcfcf"),
    grid_major=_c("#1c1c1c"), grid_minor=_c("#767676"), legend=_c("#777777"),
    tick_frame=_c("#a8a8a8"), tiers=(_c("#8c8c8c"), _c("#666666"), _c("#3c3c3c")),
    bar_line_global=_c(255, 255, 255, 130), bar_line_local=_c(0, 0, 0, 85),
    clip_outline=_c(0, 0, 0, 150), edit_outline=_c("#0a3d91"),
    dim=_c(238, 238, 238, 125), range_fill=_c(103, 141, 178, 85),
    cap_range=_c("#e08a00"), cap_local=_c("#0a3d91"),
    # ---- icons
    icon=_c(30, 30, 30),
)

DARK = dict(
    tl_bg=_c("#2a2a2d"), track=_c("#18181a"), track_empty=_c("#38383c"),
    grid_major=_c("#e0e0e0"), grid_minor=_c("#8e8e93"), legend=_c("#9c9ca1"),
    tick_frame=_c("#66666b"), tiers=(_c("#66666b"), _c("#8e8e93"), _c("#c8c8cc")),
    bar_line_global=_c(255, 255, 255, 105), bar_line_local=_c(255, 255, 255, 70),
    clip_outline=_c(0, 0, 0, 210), edit_outline=_c("#7fb0ff"),
    dim=_c(12, 12, 14, 150), range_fill=_c(110, 150, 215, 80),
    cap_range=_c("#ffa726"), cap_local=_c("#7fb0ff"),
    icon=_c(226, 226, 228),
)

name = "light"
cur = LIGHT


def set_theme(n: str):
    global name, cur
    name = "dark" if n == "dark" else "light"
    cur = DARK if name == "dark" else LIGHT


def col(key: str) -> QColor:
    return cur[key]


def palette(n: str) -> QPalette:
    """Application palette ('classic' flat look in both themes)."""
    p = QPalette()
    if n == "dark":
        t = dict(window=(45, 45, 48), text=(226, 226, 228), base=(30, 30, 33), alt=(39, 39, 42),
                 button=(66, 66, 70), hl=(66, 108, 170), tipbase=(55, 55, 60), disabled=(125, 125, 130),
                 mid=(80, 80, 85))
    else:
        t = dict(window=(238, 238, 238), text=(0, 0, 0), base=(255, 255, 255), alt=(245, 245, 245),
                 button=(222, 222, 222), hl=(103, 141, 178), tipbase=(255, 255, 220), disabled=(140, 140, 140),
                 mid=(190, 190, 190))
    c = QColor
    p.setColor(QPalette.Window, c(*t["window"]))
    p.setColor(QPalette.WindowText, c(*t["text"]))
    p.setColor(QPalette.Base, c(*t["base"]))
    p.setColor(QPalette.AlternateBase, c(*t["alt"]))
    p.setColor(QPalette.Text, c(*t["text"]))
    p.setColor(QPalette.Button, c(*t["button"]))
    p.setColor(QPalette.ButtonText, c(*t["text"]))
    p.setColor(QPalette.BrightText, c(255, 255, 255))
    p.setColor(QPalette.Highlight, c(*t["hl"]))
    p.setColor(QPalette.HighlightedText, c(255, 255, 255))
    p.setColor(QPalette.ToolTipBase, c(*t["tipbase"]))
    p.setColor(QPalette.ToolTipText, c(*t["text"]))
    p.setColor(QPalette.PlaceholderText, c(*t["disabled"]))
    p.setColor(QPalette.Link, c(110, 160, 235) if n == "dark" else c(30, 90, 190))
    p.setColor(QPalette.Mid, c(*t["mid"]))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, c(*t["disabled"]))
    return p
