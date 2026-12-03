"""Scrub bar with frame ticks, in/out range and playhead."""
import theme
from gridutil import (TL_FOOT, TL_HEIGHT, TL_MARGIN, TL_TOP, TL_TRACK, draw_playhead, draw_range_cap,
                      grid_tiers, in_cap, playhead_box, tick_level)
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QWidget

from cursors import edge_cursor

_STEPS = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]


class Timeline(QWidget):
    scrubStarted = Signal()
    scrubbed = Signal(float)   # frame-snapped time in seconds
    scrubEnded = Signal()
    wheelStep = Signal(int)    # +/- frames
    inDragged = Signal(int)    # new in frame (inclusive)
    outDragged = Signal(int)   # new out frame (inclusive)

    M = TL_MARGIN  # horizontal margin (room for the in / out caps)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(TL_HEIGHT)   # same height as the global timeline
        self.unit_frames = True          # labels and playhead box in frames (else seconds)
        self.duration = 0.0
        self.pos = 0.0
        self.in_pt = None
        self.out_pt = None
        self.fps = 24.0
        self._drag = False
        self._grab = None      # "in" | "out" while a trim line is being dragged
        self.setMouseTracking(True)

    def set_state(self, duration, pos, in_pt, out_pt, fps):
        self.duration, self.pos, self.in_pt, self.out_pt, self.fps = (
            duration or 0.0, pos or 0.0, in_pt, out_pt, fps or 24.0)
        self.update()

    # ---- mapping -------------------------------------------------------
    def _tw(self):
        return max(1, self.width() - 2 * self.M)

    def _x(self, t):
        return self.M + (t / self.duration) * self._tw() if self.duration > 0 else self.M

    def _t(self, x):
        if self.duration <= 0:
            return 0.0
        t = min(max((x - self.M) / self._tw(), 0.0), 1.0) * self.duration
        f = round(t * self.fps)
        return min(f / self.fps, max(self.duration - 1.0 / self.fps, 0.0))

    # ---- painting ------------------------------------------------------
    def paintEvent(self, _e):
        p = QPainter(self)
        w, h = self.width(), self.height()
        top, bot = TL_TOP, TL_TOP + TL_TRACK
        p.fillRect(self.rect(), theme.col("tl_bg"))
        track = QRectF(self.M, top, self._tw(), bot - top)
        p.fillRect(track, theme.col("track"))
        if self.duration <= 0:
            return

        # in/out range
        a = self._x(self.in_pt) if self.in_pt is not None else self.M
        b = self._x(self.out_pt + 1.0 / self.fps) if self.out_pt is not None else self.M + self._tw()
        p.fillRect(QRectF(a, top, max(b - a, 1), bot - top), theme.col("range_fill"))
        # the grid: lines on round seconds, whatever the unit shown. In frames mode each line is labeled
        # with the true frame number of this clip (time x its own frame rate).
        small = QFont(self.font().family(), 8)
        p.setFont(small)
        fm = QFontMetrics(small)
        px_per_frame = self._tw() / (self.duration * self.fps)
        total = int(round(self.duration * self.fps))
        px_per_sec = self._tw() / self.duration
        step = next((s for s in _STEPS if s * px_per_sec >= 70), _STEPS[-1])
        majors = []
        tt = 0.0
        while tt <= self.duration + 1e-6:
            if self.unit_frames:
                lab = str(int(round(tt * self.fps)))
            else:
                lab = f"{int(tt // 60)}:{tt % 60:04.1f}" if step < 1 else f"{int(tt // 60)}:{int(tt % 60):02d}"
            majors.append((tt, lab))
            tt += step

        # current-time box (placed now: it decides where the fps legend can go)
        cur = min(self.pos, self.duration)
        px = self._x(cur)
        text = str(int(round(cur * self.fps))) if self.unit_frames else f"{cur:.2f}s"
        box = playhead_box(px, text, w, small)

        # the clip's frame rate, above the bar at the right (like the grid legend of the global timeline)
        legend = f"{self.fps:.3f}".rstrip("0").rstrip(".") + " fps"
        lw = fm.horizontalAdvance(legend)
        lx = w - self.M - lw
        if box.right() + 6 > lx and box.left() - 6 < lx + lw:
            lx = self.M                                   # playhead is at the right end: legend to the left
        p.setPen(theme.col("legend"))
        p.drawText(QPointF(lx, top - 5), legend)

        # major grid lines across the bar too, so a length can be measured by counting them
        p.setPen(theme.col("bar_line_local"))
        for gt, _lab in majors:
            if 1e-6 < gt < self.duration - 1e-6:
                gx = self._x(gt)
                p.drawLine(QPointF(gx, top + 1), QPointF(gx, bot - 1))

        # the in / out caps are always shown (at the clip ends when never set) so they can be grabbed
        draw_range_cap(p, a, top, bot, True, theme.col("cap_local"))
        draw_range_cap(p, b, top, bot, False, theme.col("cap_local"))

        # under the bar: a tick for every frame (three lengths), then the labeled lines at the full footer height
        step_f, mid, major = grid_tiers(px_per_frame, self.fps)
        heights = (3, 5, 8)
        colors = theme.cur["tiers"]
        for f in range(0, total + 1, step_f):
            lv = tick_level(f, mid, major)
            x = self._x(f / self.fps)
            p.setPen(colors[lv])
            p.drawLine(QPointF(x, bot), QPointF(x, bot + heights[lv]))
        for gt, lab in majors:
            x = self._x(gt)
            p.setPen(QPen(theme.col("grid_major"), 1))
            p.drawLine(QPointF(x, bot), QPointF(x, bot + TL_FOOT - 1))
            if x + 3 + fm.horizontalAdvance(lab) <= w - 1:
                p.drawText(QPointF(x + 3, bot + 14), lab)

        # playhead: red line with a box showing the current frame (or seconds) of this clip
        draw_playhead(p, px, bot, text, box)

    def set_unit_frames(self, on):
        self.unit_frames = bool(on)
        self.update()

    # ---- interaction ---------------------------------------------------
    def _emit(self, x):
        t = self._t(x)
        self.pos = t
        self.update()
        self.scrubbed.emit(t)

    GRAB = 6

    def _line_x(self):
        """Pixel x of the in line and the out line (an unset point sits at its end of the track)."""
        a = self._x(self.in_pt) if self.in_pt is not None else self.M
        b = self._x(self.out_pt + 1.0 / self.fps) if self.out_pt is not None else self.M + self._tw()
        return a, b

    def _hit(self, x):
        if self.duration <= 0:
            return None
        a, b = self._line_x()
        cand = []
        if in_cap(x, a, True):
            cand.append((abs(x - a), "in"))
        if in_cap(x, b, False):
            cand.append((abs(x - b), "out"))
        return min(cand)[1] if cand else None

    def _frame_at(self, x):
        return int(round(min(max((x - self.M) / self._tw(), 0.0), 1.0) * self.duration * self.fps))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.duration > 0:
            self._drag = True
            self._grab = self._hit(e.position().x())
            self.scrubStarted.emit()
            if self._grab is None:
                self._emit(e.position().x())

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self._drag:
            if self._grab == "in":
                self.inDragged.emit(self._frame_at(x))
            elif self._grab == "out":
                self.outDragged.emit(self._frame_at(x) - 1)    # the line sits after the last included frame
            else:
                self._emit(x)
        else:
            h = self._hit(x)
            self.setCursor(Qt.ArrowCursor if h is None else edge_cursor(h))

    def mouseReleaseEvent(self, e):
        if self._drag and e.button() == Qt.LeftButton:
            self._drag = False
            self._grab = None
            self.scrubEnded.emit()

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d:
            self.wheelStep.emit(-1 if d > 0 else 1)
