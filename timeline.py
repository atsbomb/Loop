"""Scrub bar with frame ticks, in/out range and playhead."""
from gridutil import (TL_FOOT, TL_HEIGHT, TL_MARGIN, TL_TOP, TL_TRACK, draw_playhead, draw_range_cap,
                      frame_grid, grid_tiers, in_cap, playhead_box, tick_level)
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
        p.fillRect(self.rect(), QColor("#e2e2e2"))
        track = QRectF(self.M, top, self._tw(), bot - top)
        p.fillRect(track, QColor("#fafafa"))
        if self.duration <= 0:
            return

        # in/out range
        a = self._x(self.in_pt) if self.in_pt is not None else self.M
        b = self._x(self.out_pt + 1.0 / self.fps) if self.out_pt is not None else self.M + self._tw()
        p.fillRect(QRectF(a, top, max(b - a, 1), bot - top), QColor(103, 141, 178, 85))
        # the grid. Frames mode: lines on exact multiples of a round frame count (major 50f / minor 10f ...)
        # at this clip's frame rate. Seconds mode: labeled lines on round seconds, with frame ticks between.
        px_per_frame = self._tw() / (self.duration * self.fps)
        total = int(round(self.duration * self.fps))
        if self.unit_frames:
            mf, nf = frame_grid(px_per_frame)
            majors = [(f / self.fps, str(f)) for f in range(0, total + 1, mf)]
        else:
            px_per_sec = self._tw() / self.duration
            step = next((s for s in _STEPS if s * px_per_sec >= 70), _STEPS[-1])
            majors = []
            tt = 0.0
            while tt <= self.duration + 1e-6:
                lab = f"{int(tt // 60)}:{tt % 60:04.1f}" if step < 1 else f"{int(tt // 60)}:{int(tt % 60):02d}"
                majors.append((tt, lab))
                tt += step
        # major grid lines across the bar too, so a length can be measured by counting them
        p.setPen(QColor(0, 0, 0, 85))
        for gt, _lab in majors:
            if 1e-6 < gt < self.duration - 1e-6:
                gx = self._x(gt)
                p.drawLine(QPointF(gx, top + 1), QPointF(gx, bot - 1))
        # the in / out caps are always shown (at the clip ends when never set) so they can be grabbed
        draw_range_cap(p, a, top, bot, True, "#0a3d91")
        draw_range_cap(p, b, top, bot, False, "#0a3d91")

        # grid under the bar: short ticks, then the labeled major lines at the full footer height
        small = QFont(self.font().family(), 8)
        p.setFont(small)
        if self.unit_frames:
            if px_per_frame >= 5:                       # every single frame, when they are wide enough
                p.setPen(QColor("#a8a8a8"))
                for f in range(0, total + 1):
                    x = self._x(f / self.fps)
                    p.drawLine(QPointF(x, bot), QPointF(x, bot + 3))
            p.setPen(QColor("#767676"))                 # minor lines (every `nf` frames)
            for f in range(0, total + 1, nf):
                x = self._x(f / self.fps)
                p.drawLine(QPointF(x, bot), QPointF(x, bot + 5))
        else:
            step_f, mid, major = grid_tiers(px_per_frame, self.fps)
            heights = (3, 5, 8)
            colors = (QColor("#8c8c8c"), QColor("#666666"), QColor("#3c3c3c"))
            for f in range(0, total + 1, step_f):
                lv = tick_level(f, mid, major)
                x = self._x(f / self.fps)
                p.setPen(colors[lv])
                p.drawLine(QPointF(x, bot), QPointF(x, bot + heights[lv]))
        fmm = QFontMetrics(small)
        for gt, lab in majors:
            x = self._x(gt)
            p.setPen(QPen(QColor("#1c1c1c"), 1))        # labeled lines: full footer height
            p.drawLine(QPointF(x, bot), QPointF(x, bot + TL_FOOT - 1))
            if x + 3 + fmm.horizontalAdvance(lab) <= w - 1:
                p.drawText(QPointF(x + 3, bot + 14), lab)

        # playhead: red line with a box showing the current frame of this clip
        x = self._x(min(self.pos, self.duration))
        cur = min(self.pos, self.duration)
        text = str(int(round(cur * self.fps))) if self.unit_frames else f"{cur:.2f}s"
        draw_playhead(p, x, bot, text, playhead_box(x, text, w, small))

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
