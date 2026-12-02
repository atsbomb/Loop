"""Frame-grid density control shared by both timelines."""

MIN_TICK_PX = 5.0      # tolerance: ticks closer than this are thinned out


def grid_step(px_per_frame: float, fps: float) -> int:
    """Frames between drawn ticks: 1 while they are readable, else the next 'round' step.

    Steps are 1, 2, 5, 10 frames, then whole seconds (1, 2, 5, 10, 30 s ... and minutes),
    so a thinned grid still lines up with something meaningful.
    """
    fps_i = max(int(round(fps)), 1)
    cands = [1, 2, 5, 10]
    for secs in (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 18000, 36000):
        cands.append(secs * fps_i)
    if px_per_frame <= 0:
        return cands[-1]
    for c in sorted(set(cands)):
        if c * px_per_frame >= MIN_TICK_PX:
            return c
    return cands[-1]


MAJOR_PX = 40.0        # a major tick wants at least this much room


def grid_tiers(px_per_frame: float, fps: float):
    """(step, mid, major) in frames for the tiered grid.

    `step` is the minor tick spacing (see grid_step). `major` is a round number
    (10, 20, 50, 100 ... frames, then whole seconds) that is a multiple of `step` and
    has room to breathe; `mid` is half of it when that lands on the minor grid, else None.
    """
    step = grid_step(px_per_frame, fps)
    fps_i = max(int(round(fps)), 1)
    cands = set()
    for m in (1, 10, 100, 1000, 10000, 100000):
        cands.update((10 * m, 20 * m, 50 * m))
    for secs in (1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 18000, 36000):
        cands.add(secs * fps_i)
    major = None
    for c in sorted(cands):
        if c > step and c % step == 0 and c * px_per_frame >= MAJOR_PX:
            major = c
            break
    if major is None:
        return step, None, None
    half = major // 2
    mid = half if major % 2 == 0 and half > step and half % step == 0 else None
    return step, mid, major


def tick_level(k: int, mid, major) -> int:
    """0 = minor, 1 = medium, 2 = major for the tick at frame k."""
    if major and k % major == 0:
        return 2
    if mid and k % mid == 0:
        return 1
    return 0


# ---- time grid of the global timeline ------------------------------------------------
# One fixed ladder of (major, minor) spacings in seconds. Every major interval holds a whole
# number of minor ones (2-6), so the user can always count them, and the pair in use is
# printed on the ruler. Major lines are labeled; the pair is picked only by pixel width.
TIME_LADDER = [(0.5, 0.1), (1, 0.2), (2, 0.5), (5, 1), (10, 2), (15, 5), (30, 5), (60, 10),
               (120, 30), (300, 60), (600, 120), (1800, 300), (3600, 600)]
MAJOR_MIN_PX = 90.0     # a labeled major line never gets closer than this


def time_grid(px_per_sec: float):
    """(major, minor) spacing in seconds for the global timeline."""
    for major, minor in TIME_LADDER:
        if major * px_per_sec >= MAJOR_MIN_PX:
            return major, minor
    return TIME_LADDER[-1]


def fmt_interval(sec: float) -> str:
    """'0.2s', '5s', '2m', '1h' - compact name of a grid interval."""
    if sec >= 3600:
        return f"{sec / 3600:g}h"
    if sec >= 60:
        return f"{sec / 60:g}m"
    return f"{sec:g}s"


# ---- shared look of both timelines ------------------------------------------------------
# top strip (current-time box, legend) / the bar / footer (grid ticks and time labels)
TL_TOP = 17           # strip above the bar: the current-time box sits directly on the bar
TL_TRACK = 18         # the bar itself (identical on the global and the local timeline)
TL_FOOT = 17
TL_MARGIN = 14        # left / right margin: room for the start / end caps
HANDLE_W = 9          # width of a start / end cap triangle
TL_HEIGHT = TL_TOP + TL_TRACK + TL_FOOT

PLAYHEAD_COLOR = "#ff5a4d"


def playhead_box(x, text, widget_w, font):
    """Rectangle of the current-time box that sits on top of the playhead line."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont, QFontMetrics
    f = QFont(font)
    f.setBold(True)
    bw = QFontMetrics(f).horizontalAdvance(text) + 10
    bh = TL_TOP - 1.0           # from the top edge down to the bar: no gap
    bx = min(max(x - bw / 2.0, 1.0), max(widget_w - bw - 1.0, 1.0))
    return QRectF(bx, 1.0, bw, bh)


def draw_playhead(p, x, bot, text, box):
    """Red line from the box down to the bar's bottom edge; the box shows the current frame."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QFont, QPen
    red = QColor(PLAYHEAD_COLOR)
    p.setPen(QPen(red, 2))
    p.drawLine(QPointF(x, box.bottom()), QPointF(x, bot))
    p.setPen(Qt.NoPen)
    p.setBrush(red)
    p.drawRect(box)
    f = QFont(p.font())
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(box, Qt.AlignCenter, text)
    f.setBold(False)
    p.setFont(f)


def draw_range_cap(p, x, top, bot, start, color):
    """Start / end cap of a range: a line across the bar with a triangle beside it, outside the range,
    its flat side on the line and its tip pointing outwards (left of the start line, right of the end line)."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QPen, QPolygonF
    col = QColor(color)
    mid = (top + bot) / 2.0
    d = -HANDLE_W if start else HANDLE_W
    p.setPen(QPen(col, 2))
    p.drawLine(QPointF(x, top), QPointF(x, bot))
    p.setPen(Qt.NoPen)
    p.setBrush(col)
    p.drawPolygon(QPolygonF([QPointF(x, top), QPointF(x, bot), QPointF(x + d, mid)]))   # tip points outwards


def in_cap(x, line_x, start):
    """True when x is on the cap (triangle or line) of the range line at line_x."""
    if start:
        return line_x - HANDLE_W - 2 <= x <= line_x + 3
    return line_x - 3 <= x <= line_x + HANDLE_W + 2


# ---- frame grid (frames mode) -------------------------------------------------------------
# (major, minor) in whole frames: every major holds a whole number of minors, both are round numbers.
FRAME_LADDER = [(5, 1), (10, 2), (20, 5), (50, 10), (100, 20), (200, 50), (500, 100), (1000, 200),
                (2000, 500), (5000, 1000), (10000, 2000), (20000, 5000), (50000, 10000)]


def frame_grid(px_per_frame: float):
    """(major, minor) in frames: the smallest ladder row whose major spacing is >= MAJOR_MIN_PX."""
    for major, minor in FRAME_LADDER:
        if major * px_per_frame >= MAJOR_MIN_PX:
            return major, minor
    return FRAME_LADDER[-1]
