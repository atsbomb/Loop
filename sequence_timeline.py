"""Sequence (global) timeline: every clip of the session laid end to end.

Block widths are the clips' *trimmed* lengths (in..out), like clips on a track in
an editing application. Click or drag anywhere to scrub through the whole
sequence; the scrub jumps across clip boundaries.

The timeline also draws the *play range* (two vertical lines set with I and O);
playback is restricted to that region.
"""
import theme
from gridutil import (TL_FOOT, TL_HEIGHT, TL_MARGIN, TL_TOP, TL_TRACK, draw_playhead, draw_range_cap,
                      fmt_interval, in_cap, playhead_box, time_grid)
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from cursors import edge_cursor

FRAME_TICK_PX = 8.0   # single-frame ticks appear only when every frame is at least this wide
_PALETTE = ["#3b6ea5", "#4f8a6f", "#8a6f3b", "#7a5aa0", "#a05a5a", "#3b8a8a", "#8a8a3b", "#5a7aa0"]
_UNKNOWN_SECONDS = 4.0   # placeholder width until a clip's length has been read
DEFAULT_FRAMES = 200      # length of the empty timeline shown before any clip is added
DEFAULT_FPS = 24.0


class SequenceTimeline(QWidget):
    scrubStarted = Signal()
    scrubbed = Signal(int, float)   # clip index, time inside that clip's media (seconds, frame snapped)
    scrubEnded = Signal()
    wheelStep = Signal(int)         # +/- frames
    clipDoubleClicked = Signal(int)  # open this clip's local in/out timeline
    clipMoved = Signal(int, int)     # Ctrl+drag a block: from index, to index
    edgeDragged = Signal(int, str, int)   # clip index, "in" | "out", new media frame (inclusive)
    rangeDragged = Signal(int, float)     # 0 = start / 1 = end line, new global seconds (frame snapped)

    M = TL_MARGIN
    RULER = TL_TOP - 1    # the bar starts at RULER + 1; above it: current-time box and grid legend
    GRAB = 5          # pixels either side of an edge / range line that can be grabbed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(TL_HEIGHT)      # same height as the local timeline
        self.unit_frames = True             # labels / legend / playhead box in frames (else seconds)
        self.setMouseTracking(True)
        self._items = []        # dicts: name, in_t, length, fps, known, exists
        self._starts = []       # global start (s) of every block
        self._total = 0.0
        self._cur = -1
        self._local = 0.0
        self._mode = None        # active drag: ("scrub",) | ("range", w) | ("edge", i, w, x0, f0)
        self._frozen = None      # total length the scale is pinned to while an edge / line is dragged
        self._reorder = None
        self._edit = -1          # clip whose local timeline is open (outlined)
        self._range = None       # (start, end) global seconds, or None = whole sequence

    # ---- data ------------------------------------------------------------
    def set_clips(self, items):
        self._items = items
        self._starts = []
        t = 0.0
        for it in items:
            self._starts.append(t)
            t += self._len(it)
        self._total = t
        self.update()

    def set_playhead(self, index, local_seconds):
        if (index, local_seconds) != (self._cur, self._local):
            self._cur, self._local = index, max(0.0, local_seconds)
            self.update()

    def set_edit_index(self, i):
        if i != self._edit:
            self._edit = i
            self.update()

    def set_play_range(self, rng):
        if rng != self._range:
            self._range = rng
            self.update()

    def start_of(self, i):
        return self._starts[i] if 0 <= i < len(self._starts) else 0.0

    def length_of(self, i):
        return self._len(self._items[i]) if 0 <= i < len(self._items) else 0.0

    def _off(self, it):
        """Media time of the clip's first included frame."""
        return it["in_t"] or 0.0

    def global_time(self):
        """Current playhead position on the whole sequence, in seconds."""
        if 0 <= self._cur < len(self._starts):
            it = self._items[self._cur]
            return self._starts[self._cur] + min(self._local, self._len(it))
        return 0.0

    def total(self):
        return self._total

    @staticmethod
    def _frames(it):
        fps = it["fps"] or DEFAULT_FPS
        return max(int(round(DEFAULT_FPS * _UNKNOWN_SECONDS)) if not it["known"]
                   else int(round(it["length"] * fps)), 0)

    def total_frames(self):
        """Length of the whole sequence in frames (each clip counted at its own frame rate)."""
        return sum(self._frames(it) for it in self._items)

    def set_unit_frames(self, on):
        self.unit_frames = bool(on)
        self.update()

    def _frame_at(self, t):
        """True sequence frame number at global time t: every clip counted at its own frame rate."""
        n = 0
        for i, it in enumerate(self._items):
            ln = self._len(it)
            if t < self._starts[i] + ln - 1e-9 or i == len(self._items) - 1:
                return n + int(round(max(t - self._starts[i], 0.0) * (it["fps"] or DEFAULT_FPS)))
            n += self._frames(it)
        return int(round(t * DEFAULT_FPS))

    def _grid(self):
        """(major, minor, legend): grid spacing in seconds, the same in seconds and in frames mode."""
        major, minor = time_grid(self._tw() / self._T())
        return major, minor, f"grid: major {fmt_interval(major)} \u00b7 minor {fmt_interval(minor)}"

    def global_frame(self):
        """Current playhead position on the whole sequence, in frames."""
        if not (0 <= self._cur < len(self._items)):
            return 0
        n = sum(self._frames(it) for it in self._items[:self._cur])
        it = self._items[self._cur]
        local = int(round(self._local * (it["fps"] or DEFAULT_FPS)))
        return n + min(max(local, 0), max(self._frames(it) - 1, 0))

    def scrub_global(self, g):
        """Scrub to a global time (seconds), crossing clip boundaries."""
        if not self._items or self._total <= 0:
            return
        g = min(max(g, 0.0), self._total)
        self._emit(self.M + g / self._total * self._tw())

    @staticmethod
    def _len(it):
        return it["length"] if it["known"] else _UNKNOWN_SECONDS   # trimmed (in..out) length

    # ---- mapping -----------------------------------------------------------
    def _tw(self):
        return max(1, self.width() - 2 * self.M)

    def _T(self):
        if self._frozen:
            return self._frozen
        return self._total if self._total > 0 else DEFAULT_FRAMES / DEFAULT_FPS

    def _x(self, t):
        T = self._T()
        return self.M + (t / T) * self._tw() if T > 0 else self.M

    def _locate(self, x):
        """(clip index, seconds into that clip's trimmed range) for a pixel x."""
        if not self._items or self._total <= 0:
            return None
        g = min(max((x - self.M) / self._tw(), 0.0), 1.0) * self._T()
        g = min(g, self._total)
        i = 0
        for k, s in enumerate(self._starts):
            if s <= g:
                i = k
        it = self._items[i]
        fps = it["fps"] or 24.0
        ln = self._len(it)
        local = min(max(g - self._starts[i], 0.0), max(ln - 1.0 / fps, 0.0))
        return i, int(local * fps + 1e-6) / fps

    # ---- painting ----------------------------------------------------------------
    def _draw_foot(self, p, bot, total, fm):
        """Grid under the bar: short, grey minor ticks; major lines run the full height of the
        footer in near-black, with their label to the right."""
        major, minor, _ = self._grid()
        n_minor = int(round(major / minor))
        foot = TL_FOOT - 1
        k = 0
        while k * minor <= total + 1e-6:
            t = k * minor
            x = self._x(t)
            if k % n_minor == 0:
                p.setPen(QPen(theme.col("grid_major"), 1))
                p.drawLine(QPointF(x, bot), QPointF(x, bot + foot))
                if self.unit_frames:
                    label = str(self._frame_at(t))            # true frame number at this line
                else:
                    label = f"{int(t // 60)}:{t % 60:04.1f}" if major < 1 else f"{int(t // 60)}:{int(round(t % 60)):02d}"
                if x + 3 + fm.horizontalAdvance(label) <= self.width() - 1:
                    p.drawText(QPointF(x + 3, bot + 14), label)
            else:
                p.setPen(QPen(theme.col("grid_minor"), 1))
                p.drawLine(QPointF(x, bot), QPointF(x, bot + 5))
            k += 1

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), theme.col("tl_bg"))
        top, bot = TL_TOP, TL_TOP + TL_TRACK
        p.fillRect(QRectF(self.M, top, self._tw(), bot - top), theme.col("track"))
        small = QFont(self.font().family(), 8)
        p.setFont(small)
        fm = QFontMetrics(small)
        empty = not self._items or self._total <= 0
        major, minor, legend = self._grid()

        # playhead box first (its position decides where the legend can go)
        box = text = px = None
        if not empty and 0 <= self._cur < len(self._items):
            it = self._items[self._cur]
            px = self._x(self._starts[self._cur] + min(self._local, self._len(it)))
            text = str(self.global_frame()) if self.unit_frames else f"{self.global_time():.2f}s"
            box = playhead_box(px, text, w, small)

        # legend in the strip above the bar: what the major / minor grid lines mean
        lw = fm.horizontalAdvance(legend)
        lx = w - self.M - lw
        if box is not None and box.right() + 6 > lx and box.left() - 6 < lx + lw:
            lx = self.M                                   # playhead is at the right end: legend to the left
        p.setPen(theme.col("legend"))
        p.drawText(QPointF(lx, top - 5), legend)

        if empty:
            # default empty bar: 200 frames at 24 fps, no clips
            r = QRectF(self.M + 0.5, top, self._tw() - 1.0, bot - top)
            p.fillRect(r, theme.col("track_empty"))
            p.setPen(QPen(QColor(0, 0, 0, 90), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            self._draw_foot(p, bot, DEFAULT_FRAMES / DEFAULT_FPS, fm)
            return

        # clip blocks: one line, the clip name
        for i, it in enumerate(self._items):
            x0 = self._x(self._starts[i])
            x1 = self._x(self._starts[i] + self._len(it))
            r = QRectF(x0 + 0.5, top, max(x1 - x0 - 1.0, 1.0), bot - top)
            base = QColor(_PALETTE[i % len(_PALETTE)])
            if not it["exists"]:
                base = QColor("#7a3a3a")
            p.fillRect(r, base)
            if not it["known"] and it["exists"]:
                p.fillRect(r, QBrush(QColor(255, 255, 255, 90), Qt.BDiagPattern))
            ed = i == self._edit
            p.setPen(QPen(theme.col("edit_outline") if ed else theme.col("clip_outline"), 2 if ed else 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))

        # major grid lines across the bar too, so a length can be measured by counting them
        p.setPen(theme.col("bar_line_global"))
        k = 1
        while k * major < self._total - 1e-6:
            x = self._x(k * major)
            p.drawLine(QPointF(x, top + 1), QPointF(x, bot - 1))
            k += 1

        for i, it in enumerate(self._items):
            x0 = self._x(self._starts[i])
            x1 = self._x(self._starts[i] + self._len(it))
            r = QRectF(x0 + 0.5, top, max(x1 - x0 - 1.0, 1.0), bot - top)
            if r.width() > 28:
                p.setPen(QColor("#ffffff"))
                name = it["name"]
                y = r.top() + (r.height() + fm.ascent() - fm.descent()) / 2.0
                p.drawText(QPointF(r.left() + 5, y), fm.elidedText(name, Qt.ElideRight, int(r.width() - 10)))

        # grid under the bar; single-frame ticks when zoomed in far enough
        self._draw_foot(p, bot, self._total, fm)
        pps = self._tw() / self._T()
        for i, it in enumerate(self._items):
            if not (it["known"] and it["exists"] and it["fps"]):
                continue
            fps = it["fps"]
            if pps / fps < FRAME_TICK_PX:
                continue
            p.setPen(theme.col("tick_frame"))
            for k in range(1, int(round(it["length"] * fps))):
                x = self._x(self._starts[i] + k / fps)
                p.drawLine(QPointF(x, bot), QPointF(x, bot + 2))

        # play range: dim everything outside it; the start / end caps are always drawn (at the ends of
        # the bar while no range is set) so they can always be grabbed
        xs, xe = self._range_x()
        dim = theme.col("dim")
        p.fillRect(QRectF(self.M, top, max(xs - self.M, 0), bot - top), dim)
        p.fillRect(QRectF(xe, top, max(self.M + self._tw() - xe, 0), bot - top), dim)
        draw_range_cap(p, xs, top, bot, True, theme.col("cap_range"))
        draw_range_cap(p, xe, top, bot, False, theme.col("cap_range"))

        # playhead: red line with a box showing the current (sequence) frame
        if box is not None:
            draw_playhead(p, px, bot, text, box)

    # ---- interaction ------------------------------------------------------------------
    def _emit(self, x):
        loc = self._locate(x)
        if loc is None:
            return
        i, local = loc
        it = self._items[i]
        self.scrubbed.emit(i, self._off(it) + local)

    def _index_at(self, x):
        loc = self._locate(x)
        return None if loc is None else loc[0]

    def snap_global(self, g, end):
        """Public: frame-snap a global time (start lines floor, end lines round)."""
        if not self._items or self._total <= 0:
            return g
        return self._snap_global(g, end)

    def _snap_global(self, g, end):
        """Frame-snap a global time. Start lines floor to a frame start, end lines round to a boundary."""
        g = min(max(g, 0.0), self._total)
        i = 0
        for k, st in enumerate(self._starts):
            if st <= g + 1e-9:
                i = k
        fps = self._items[i]["fps"] or 24.0
        local = g - self._starts[i]
        fr = round(local * fps) if end else int(local * fps + 1e-6)
        return min(self._starts[i] + fr / fps, self._total)

    def _range_x(self):
        """Pixel x of the play range start and end (the ends of the bar while a side is open)."""
        r = self._range or (None, None)
        xs = self._x(r[0]) if r[0] is not None else self._x(0.0)
        xe = self._x(r[1]) if r[1] is not None else self._x(self._total)
        return xs, xe

    def _hit(self, x, y):
        """What a press at (x, y) would grab: ("range", w) | ("edge", i, "in"/"out") | None."""
        if not self._items or self._total <= 0:
            return None
        top = self.RULER + 1
        edge = None
        for i, it in enumerate(self._items):
            if not (it["known"] and it["exists"]):
                continue
            x0 = self._x(self._starts[i])
            x1 = self._x(self._starts[i] + self._len(it))
            if abs(x - x1) <= self.GRAB and x <= x1 + 0.5:
                edge = (i, "out", abs(x - x1))
            elif abs(x - x0) <= self.GRAB and x > x0 - 0.5:
                if edge is None or abs(x - x0) < edge[2]:
                    edge = (i, "in", abs(x - x0))
        xs, xe = self._range_x()
        rng = None
        if in_cap(x, xs, True) and (not in_cap(x, xe, False) or abs(x - xs) <= abs(x - xe)):
            rng = ("range", 0)
        elif in_cap(x, xe, False):
            rng = ("range", 1)
        if rng:
            return rng
        if edge and y >= top:
            return ("edge", edge[0], edge[1])
        return None

    def _hover_cursor(self, h):
        """The cursor names the thing that will move: IN / OUT of a clip, START / END of the play range."""
        if h is None:
            self.setCursor(Qt.ArrowCursor)
        elif h[0] == "range":
            self.setCursor(edge_cursor("start" if h[1] == 0 else "end"))
        else:
            self.setCursor(edge_cursor(h[2]))

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton and self._items:
            if self._hit(e.position().x(), e.position().y()):
                return
            self._mode = None
            i = self._index_at(e.position().x())
            if i is not None:
                self.clipDoubleClicked.emit(i)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or not self._items:
            return
        x, y = e.position().x(), e.position().y()
        if e.modifiers() & Qt.ControlModifier:
            self._reorder = self._index_at(x)
            self.setCursor(Qt.ClosedHandCursor)
            return
        hit = self._hit(x, y)
        if hit and hit[0] == "range":
            self._mode = ("range", hit[1])
            self._frozen = self._total
        elif hit:
            _, i, which = hit
            it = self._items[i]
            self._mode = ("edge", i, which, x, it["b"] if which == "out" else it["a"])
            self._frozen = self._total
        else:
            self._mode = ("scrub",)
        self.scrubStarted.emit()
        if self._mode[0] == "scrub":
            self._emit(x)

    def mouseMoveEvent(self, e):
        x, y = e.position().x(), e.position().y()
        m = self._mode
        if m is None:
            if self._reorder is None:
                self._hover_cursor(self._hit(x, y))
            return
        if m[0] == "scrub":
            self._emit(x)
        elif m[0] == "range":
            g = (x - self.M) / self._tw() * self._T()
            self.rangeDragged.emit(m[1], self._snap_global(g, end=(m[1] == 1)))
        else:
            _, i, which, x0, f0 = m
            it = self._items[i]
            pps = self._tw() / self._T()
            df = int(round((x - x0) / pps * (it["fps"] or 24.0)))
            self.edgeDragged.emit(i, which, f0 + df)

    def mouseReleaseEvent(self, e):
        if self._reorder is not None and e.button() == Qt.LeftButton:
            src, self._reorder = self._reorder, None
            self.unsetCursor()
            dst = self._index_at(e.position().x())
            if dst is not None and dst != src:
                self.clipMoved.emit(src, dst)
            return
        if self._mode is not None and e.button() == Qt.LeftButton:
            self._mode = None
            self._frozen = None
            self.update()
            self.scrubEnded.emit()
            self._hover_cursor(self._hit(e.position().x(), e.position().y()))

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d:
            self.wheelStep.emit(-1 if d > 0 else 1)
