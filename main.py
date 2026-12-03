"""Loop - a stripped-down movie player for day-to-day animation review."""
import os
import queue
import sys
import threading

from PySide6.QtGui import QCursor
from PySide6.QtCore import QPointF, QRectF, QSettings, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel,
    QMainWindow, QMenuBar, QMessageBox, QProgressDialog, QPushButton, QVBoxLayout, QWidget,
)

import theme
from session import Clip, Session
from sequence_timeline import SequenceTimeline

try:
    import av  # noqa: F401  (PyAV does the decoding)
except ImportError:  # pragma: no cover
    sys.exit("Loop needs PyAV:  pip install av")

def make_icon(kind: str) -> QIcon:
    """Transport icons drawn by hand (in the theme's icon color), so they look the same in every widget style."""
    ICON_COLOR = theme.col("icon")
    S = 48
    pm = QPixmap(S, S)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(ICON_COLOR)
    m, c = 11, S / 2

    def tri(x0, x1):   # triangle pointing from x0 (base) to x1 (tip)
        p.drawPolygon(QPolygonF([QPointF(x0, m), QPointF(x0, S - m), QPointF(x1, c)]))

    if kind == "play":
        tri(m + 3, S - m)
    elif kind == "pause":
        p.drawRect(m + 2, m, 8, S - 2 * m)
        p.drawRect(S - m - 10, m, 8, S - 2 * m)
    elif kind == "step_fwd":
        tri(m, S - m)
    elif kind == "step_back":
        tri(S - m, m)
    elif kind == "next_clip":
        tri(m - 2, c + 6)
        tri(c - 4, S - m)
        p.drawRect(S - m + 1, m, 4, S - 2 * m)
    elif kind == "prev_clip":
        tri(S - m + 2, c - 6)
        tri(c + 4, m)
        p.drawRect(m - 5, m, 4, S - 2 * m)
    elif kind == "once":                       # arrow running into a wall: plays once and stops
        p.drawRect(QRectF(m - 3, c - 3, 18, 6))
        p.drawPolygon(QPolygonF([QPointF(m + 14, c - 10), QPointF(m + 14, c + 10), QPointF(m + 28, c)]))
        p.drawRect(QRectF(m + 30, c - 12, 4, 24))
    elif kind == "pingpong":                   # arrow with a head at both ends
        p.drawRect(QRectF(14, c - 3, S - 28, 6))
        p.drawPolygon(QPolygonF([QPointF(18, c - 10), QPointF(18, c + 10), QPointF(5, c)]))
        p.drawPolygon(QPolygonF([QPointF(S - 18, c - 10), QPointF(S - 18, c + 10), QPointF(S - 5, c)]))
    elif kind in ("unit_frames", "unit_seconds"):   # what the timeline labels show: frames / seconds
        from PySide6.QtGui import QFont
        f = QFont()
        f.setBold(True)
        f.setPixelSize(22 if kind == "unit_frames" else 20)
        p.setFont(f)
        p.setPen(ICON_COLOR)
        p.drawText(QRectF(0, 0, S, S), Qt.AlignCenter, "fr" if kind == "unit_frames" else "sec")
    elif kind == "loop":                       # circular arrow
        import math
        r = (S - 2 * m) / 2.0 + 1
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ICON_COLOR, 4.5, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(QRectF(c - r, c - r, 2 * r, 2 * r), 35 * 16, 275 * 16)
        th = math.radians(310)                  # end of the arc; arrow head follows its tangent
        ex, ey = c + r * math.cos(th), c - r * math.sin(th)
        tx, ty = -math.sin(th), -math.cos(th)
        nx, ny = -ty, tx
        p.setPen(Qt.NoPen)
        p.setBrush(ICON_COLOR)
        p.drawPolygon(QPolygonF([QPointF(ex + tx * 9, ey + ty * 9),
                                 QPointF(ex + nx * 8, ey + ny * 8), QPointF(ex - nx * 8, ey - ny * 8)]))
    p.end()
    return QIcon(pm)
MOVIE_FILTER = ("Movies (*.mov *.mp4 *.m4v *.mkv *.avi *.webm *.mxf *.mpg *.mpeg *.wmv *.flv "
                "*.ogv *.gif *.exr *.png *.jpg);;All files (*)")


def apply_theme(app: QApplication, name: str):
    """Flat 'classic' widget style with the light or the dark palette."""
    from PySide6.QtWidgets import QStyleFactory
    app.setStyle("Windows" if "Windows" in QStyleFactory.keys() else "Fusion")
    app.setPalette(theme.palette(name))


class _ExportThread(QThread):
    progress = Signal(int, int)
    finished_ok = Signal(str, bool)     # error text ("" = fine), cancelled

    def __init__(self, specs, path, parent=None):
        super().__init__(parent)
        self._specs, self._path = specs, path
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        import exporter
        try:
            exporter.export_movie(self._specs, self._path, progress=self.progress.emit,
                                  cancelled=lambda: self._cancel)
            self.finished_ok.emit("", False)
        except exporter.ExportCancelled:
            self.finished_ok.emit("", True)
        except Exception as e:
            self.finished_ok.emit(f"{type(e).__name__}: {e}", False)


LOOP_MODES = ("once", "loop", "pingpong")
LOOP_TIPS = {"once": "Play once, then stop", "loop": "Loop", "pingpong": "Ping-pong (forward, then backward)"}


class MainWindow(QMainWindow):
    def __init__(self, argv):
        super().__init__()
        from player import Player, probe_video
        self._probe_video = probe_video
        from timeline import Timeline

        self.settings = QSettings("Loop", "Loop")
        mode = str(self.settings.value("loopMode", "loop"))
        self.loop_mode = mode if mode in LOOP_MODES else "loop"   # "once" | "loop" | "pingpong"
        self.unit_frames = str(self.settings.value("unitFrames", "true")).lower() != "false"
        self._rev_resume = None     # (clip, frame) where a backwards run was paused
        self._pending_rev = False   # play backwards as soon as the clip being loaded is ready
        self.session = Session()
        self.cur = -1
        self.fps = 24.0
        self._loaded_path = None
        self._pending = None            # (seek_time, play) applied when the file is ready
        self._scrubbing = False
        self._resume_after_scrub = False
        self._last_sig = None
        self._scrub_target = None       # (clip index, media time) the user is dragging to
        self._seq_sig = None
        self._probing = set()
        self._probe_q = queue.SimpleQueue()

        self.setAcceptDrops(True)
        self.resize(1360, 820)

        # --- widgets
        self.player = Player(self)
        self.video = self.player.widget
        self.video.setMinimumSize(480, 270)
        self.timeline = Timeline()
        self.seq = SequenceTimeline()
        self.timeline.setVisible(False)   # local in/out timeline: opened by double-clicking a clip bar

        def btn(icon, tip, slot):
            b = QPushButton(make_icon(icon), "")
            b.setIconSize(QSize(22, 22))
            b.setFixedSize(30, 30)       # square
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            self._icon_buttons.append((b, icon))
            return b
        self._icon_buttons = []
        self._icon_play, self._icon_pause = make_icon("play"), make_icon("pause")
        self.play_btn = btn("play", "Play/Pause (Space)", self.toggle_play)
        bar_host = QWidget()
        bar = QHBoxLayout(bar_host)
        bar.setContentsMargins(4, 0, 6, 0)
        bar.setSpacing(0)                # playback buttons touch each other
        bar.addWidget(btn("prev_clip", "Previous clip (Up)", lambda: self.step_clip(-1)))
        bar.addWidget(btn("step_back", "Back 1 frame (Left)", lambda: self.step_frames(-1)))
        bar.addWidget(self.play_btn)
        bar.addWidget(btn("step_fwd", "Forward 1 frame (Right)", lambda: self.step_frames(1)))
        bar.addWidget(btn("next_clip", "Next clip (Down)", lambda: self.step_clip(1)))
        self.loop_btn = btn(self.loop_mode, "", self._cycle_loop_mode)
        bar.addWidget(self.loop_btn)
        self._show_loop_mode()
        self.unit_btn = btn("unit_frames", "", self._toggle_unit)
        bar.addWidget(self.unit_btn)
        self._show_unit()
        bar.addStretch(1)
        bar.addSpacing(12)
        self.speed = QComboBox()
        for s in (0.1, 0.25, 0.5, 1.0, 1.5, 2.0):
            self.speed.addItem(f"{s:g}x", s)
        self.speed.setCurrentIndex(3)
        self.speed.setFocusPolicy(Qt.NoFocus)
        self.speed.currentIndexChanged.connect(lambda: setattr(self.player, "speed", self.speed.currentData()))
        bar.addWidget(self.speed)

        central = QWidget()
        lv = QVBoxLayout(central)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        lv.addWidget(self.seq)
        lv.addWidget(self.timeline)
        lv.addWidget(self.video, 1)
        self.setCentralWidget(central)

        # playback toolbar sits on the same row as the menu, right next to it
        self._menubar = QMenuBar()
        self._menubar.setNativeMenuBar(False)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        rl.addWidget(self._menubar, 0, Qt.AlignVCenter)
        rl.addWidget(bar_host, 1)
        self.setMenuWidget(row)
        self._style_menubar()

        self.timeline.scrubStarted.connect(self._scrub_start)
        self.timeline.scrubbed.connect(self._scrub)
        self.timeline.scrubEnded.connect(self._scrub_end)
        self.timeline.wheelStep.connect(self.step_frames)
        self.timeline.inDragged.connect(lambda f: self._drag_local("in", f))
        self.timeline.outDragged.connect(lambda f: self._drag_local("out", f))
        self.seq.scrubStarted.connect(self._scrub_start)
        self.seq.scrubbed.connect(self._seq_scrub)
        self.seq.scrubEnded.connect(self._scrub_end)
        self.seq.wheelStep.connect(self.step_frames)
        self.seq.clipDoubleClicked.connect(self._open_local)
        self.seq.clipMoved.connect(self.move_clip)
        self.seq.edgeDragged.connect(self.edit_edge)
        self.seq.rangeDragged.connect(self.drag_range)
        self.video.dragStarted.connect(self._vp_start)
        self.video.dragMoved.connect(self._vp_move)
        self.video.dragEnded.connect(self._scrub_end)
        self.player.loaded.connect(self._on_file_loaded)
        self.player.finished.connect(self._on_clip_end)
        self.player.advanced.connect(self._on_advanced)
        self.player.directionChanged.connect(self.apply_loop)
        self.player.error.connect(lambda m: self.statusBar().showMessage(f"Playback error: {m}", 8000))

        self._build_menus()
        self.video.setFocus()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(10)

        geo = self.settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        self._update_title()
        QTimer.singleShot(0, lambda: self._open_startup(argv))

    # ================================================================ menus
    def _act(self, menu, text, slot, shortcut=None):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.triggered.connect(lambda _=False: slot())
        menu.addAction(a)
        self.addAction(a)
        return a

    def _style_menubar(self):
        """The menu bar takes the UI's background color (it used to be a shade of its own), in either theme."""
        pal = QApplication.palette()
        bg, fg = pal.window().color().name(), pal.windowText().color().name()
        hl, hlt = pal.highlight().color().name(), pal.highlightedText().color().name()
        self._menubar.setStyleSheet(
            f"QMenuBar {{ background-color: {bg}; color: {fg}; border: none; }}"
            f"QMenuBar::item {{ background: transparent; padding: 4px 8px; }}"
            f"QMenuBar::item:selected, QMenuBar::item:pressed {{ background-color: {hl}; color: {hlt}; }}")

    def _set_dark(self, on):
        """View > Dark Theme: switch the whole UI between the dark and the light theme."""
        n = "dark" if on else "light"
        theme.set_theme(n)
        self.settings.setValue("theme", n)
        apply_theme(QApplication.instance(), n)
        self._style_menubar()
        for b, kind in self._icon_buttons:
            if b not in (self.play_btn, self.loop_btn, self.unit_btn):
                b.setIcon(make_icon(kind))
        self._icon_play, self._icon_pause = make_icon("play"), make_icon("pause")
        self.play_btn.setIcon(self._icon_pause if self.player.playing else self._icon_play)
        self._show_loop_mode()
        self._show_unit()
        self.seq.update()
        self.timeline.update()
        self.video.update()

    def _build_menus(self):
        m = self._menubar.addMenu("&File")
        self._act(m, "New Session", self.new_session, "Ctrl+N")
        self._act(m, "Open Session…", self.open_session_dialog, "Ctrl+Shift+O")
        self._act(m, "Save Session", self.save_session, "Ctrl+S")
        self._act(m, "Save Session As…", self.save_session_as, "Ctrl+Shift+S")
        m.addSeparator()
        self._act(m, "Open Movie…", self.open_movie_dialog, "Ctrl+O")
        self._act(m, "Add Movies to Session…", self.add_movie_dialog, "Ctrl+Shift+A")
        self._act(m, "Download from URL (yt-dlp)…", self.open_downloader, "Ctrl+D")
        m.addSeparator()
        self._act(m, "Export as Movie (MP4)…", self.export_movie, "Ctrl+E")
        m.addSeparator()
        self._act(m, "Quit", self.close, "Ctrl+Q")

        m = self._menubar.addMenu("&Edit")
        self._act(m, "Set In  (local timeline) / Play Range Start", self.key_in, "I")
        self._act(m, "Set Out  (local timeline) / Play Range End", self.key_out, "O")
        self._act(m, "Clear In/Out  (local timeline) / Clear Play Range", self.key_clear, "Alt+X")
        self._act(m, "Remove Clip from Session", self.remove_clip, "Delete")
        self._act(m, "Close Clip In/Out Timeline", self._close_local, "Esc")

        m = self._menubar.addMenu("&Playback")
        self._act(m, "Play / Pause", self.toggle_play, "Space")
        self._act(m, "Back 1 Frame", lambda: self.step_frames(-1), "Left")
        self._act(m, "Forward 1 Frame", lambda: self.step_frames(1), "Right")
        self._act(m, "Back 10 Frames", lambda: self.step_frames(-10), "Shift+Left")
        self._act(m, "Forward 10 Frames", lambda: self.step_frames(10), "Shift+Right")
        self._act(m, "Go to Clip Start (In)", lambda: self.goto_edge(False), "Home")
        self._act(m, "Go to Clip End (Out)", lambda: self.goto_edge(True), "End")
        self._act(m, "Previous Clip", lambda: self.step_clip(-1), "Up")
        self._act(m, "Next Clip", lambda: self.step_clip(1), "Down")
        m.addSeparator()
        self._act(m, "Set Play Range Start", self.set_play_start)
        self._act(m, "Set Play Range End", self.set_play_end)
        self._act(m, "Clear Play Range", self.clear_play_range)
        self._act(m, "Play Range = Next Clip", lambda: self.range_to_clip(1), "Ctrl+Right")
        self._act(m, "Play Range = Previous Clip", lambda: self.range_to_clip(-1), "Ctrl+Left")
        self._act(m, "Expand Play Range by One Clip Each Side", lambda: self.range_grow(1), "Ctrl+Up")
        self._act(m, "Shrink Play Range by One Clip Each Side", lambda: self.range_grow(-1), "Ctrl+Down")
        self._act(m, "Expand Play Range by 0.5 s Each Side", lambda: self.range_nudge(1), "Ctrl+Shift+Up")
        self._act(m, "Shrink Play Range by 0.5 s Each Side", lambda: self.range_nudge(-1), "Ctrl+Shift+Down")
        m.addSeparator()
        self._act(m, "Mute", self.toggle_mute, "M")

        m = self._menubar.addMenu("&View")
        self.dark_action = QAction("Dark Theme", self)
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(theme.name == "dark")
        self.dark_action.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.dark_action.toggled.connect(self._set_dark)
        m.addAction(self.dark_action)
        self.addAction(self.dark_action)

    # ================================================================ helpers
    def current_clip(self):
        return self.session.clips[self.cur] if 0 <= self.cur < len(self.session.clips) else None

    def _out_excl(self, clip):
        return None if clip.out_pt is None else clip.out_pt + 1.0 / self.fps

    def _mark_dirty(self):
        self.session.dirty = True
        self._update_title()

    def _update_title(self):
        name = os.path.basename(self.session.path) if self.session.path else "Untitled"
        self.setWindowTitle(f"Loop - {name}{' *' if self.session.dirty else ''}")

    def refresh_list(self):
        self._seq_sig = None
        self._probe_missing()

    def move_clip(self, src, dst):
        """Ctrl+drag a clip bar on the global timeline to reorder the edit."""
        n = len(self.session.clips)
        if not (0 <= src < n and 0 <= dst < n) or src == dst:
            return
        cur_clip = self.current_clip()
        c = self.session.clips.pop(src)
        self.session.clips.insert(dst, c)
        self.cur = self.session.clips.index(cur_clip) if cur_clip in self.session.clips else -1
        self._seq_sig = None
        self._mark_dirty()
        self.apply_loop()

    # ---- local (per clip) timeline ----------------------------------------------
    def _open_local(self, idx):
        if not (0 <= idx < len(self.session.clips)):
            return
        if self.timeline.isVisible() and idx == self.cur:
            self._close_local()
            return
        if idx != self.cur:
            self.load_clip(idx, play=False)
        self.timeline.setVisible(True)
        self._last_sig = None

    def _close_local(self):
        self.timeline.setVisible(False)

    # ---- drag on the viewport scrubs the whole sequence ---------------------------
    def _vp_start(self):
        self._vp_g0 = self.seq.global_time()
        self._scrub_start()

    def _vp_move(self, frac):
        self.seq.scrub_global(self._vp_g0 + frac * self.seq.total())

    # ================================================================ loading
    def load_clip(self, idx, play=False, start_t=None, reverse=False):
        if not (0 <= idx < len(self.session.clips)):
            return
        clip = self.session.clips[idx]
        self.cur = idx
        self.session.current = idx
        if not clip.exists:
            self.statusBar().showMessage(f"Missing file: {clip.path}", 6000)
            return
        start = start_t if start_t is not None else (clip.in_pt or 0.0)
        if self._loaded_path == clip.path and self.player.ready:
            self._pending = None
            self.player.pause()
            self.apply_loop()
            self._seek_time(start)
            if play and not (reverse and self.player.play(reverse=True)):
                if reverse:
                    self._reverse_boundary()
                else:
                    self.player.play()
        else:
            self._loaded_path = clip.path
            self._pending = (start, play)
            self._pending_rev = reverse
            self.player.load(clip.path)
        self.statusBar().showMessage(clip.path)

    def _on_file_loaded(self):
        clip = self.current_clip()
        if clip is None or clip.path != self._loaded_path:
            return
        self.fps = self.player.fps
        t, play = self._pending or (clip.in_pt or 0.0, False)
        self._pending = None
        self.apply_loop()
        self._seek_time(t)
        rev, self._pending_rev = self._pending_rev, False
        if play:
            if rev:
                if not self.player.play(reverse=True):      # nothing left to play backwards here
                    self._reverse_boundary()
            else:
                self.player.play()
        if self._scrub_target is not None:
            self._drive_scrub()                     # the user moved on while this clip was opening

    def add_paths(self, paths, load_first=True):
        was_empty = not self.session.clips
        first_new = len(self.session.clips)
        for p in paths:
            self.session.clips.append(Clip(os.path.abspath(p)))
        self.refresh_list()
        self._mark_dirty()
        if self.cur >= 0:
            self.apply_loop()
        if paths and (was_empty or load_first):
            self.load_clip(first_new if not was_empty else 0, play=False)

    def _open_startup(self, argv):
        files = [a for a in argv if os.path.exists(a)]
        if len(files) == 1 and files[0].lower().endswith(".json"):
            self.open_session(files[0])
        elif files:
            self.add_paths(files)

    # ================================================================ session ops
    def maybe_save(self):
        if not self.session.dirty or not self.session.clips:
            return True
        r = QMessageBox.question(self, "Loop", "Save changes to the session?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return self.save_session()
        return True

    def new_session(self):
        if not self.maybe_save():
            return
        self.session = Session()
        self.cur = -1
        self._loaded_path = None
        self.player.unload()
        self.timeline.setVisible(False)
        self.refresh_list()
        self._update_title()

    def open_session_dialog(self):
        if not self.maybe_save():
            return
        p, _ = QFileDialog.getOpenFileName(self, "Open session", self._dir(), "Loop session (*.json)")
        if p:
            self.open_session(p)

    def open_session(self, path):
        try:
            s = Session.load(path)
        except Exception as e:
            QMessageBox.warning(self, "Loop", f"Could not open session:\n{e}")
            return
        self.session = s
        self.settings.setValue("last_dir", os.path.dirname(path))
        self._loaded_path = None
        self.cur = -1
        self.refresh_list()
        self._update_title()
        missing = [c.name for c in s.clips if not c.exists]
        if missing:
            self.statusBar().showMessage(f"{len(missing)} missing file(s): " + ", ".join(missing[:3]), 8000)
        if s.clips:
            self.load_clip(min(max(s.current, 0), len(s.clips) - 1))

    def save_session(self):
        if not self.session.path:
            return self.save_session_as()
        return self._write(self.session.path)

    def save_session_as(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save session", self._dir(), "Loop session (*.json)")
        if not p:
            return False
        if not p.lower().endswith(".json"):
            p += ".json"
        return self._write(p)

    def _write(self, path):
        try:
            self.session.current = max(self.cur, 0)
            self.session.save(path)
        except Exception as e:
            QMessageBox.warning(self, "Loop", f"Could not save session:\n{e}")
            return False
        self.settings.setValue("last_dir", os.path.dirname(path))
        self._update_title()
        return True

    def _dir(self):
        return self.settings.value("last_dir", os.path.expanduser("~"))

    def open_movie_dialog(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Open movie", self._dir(), MOVIE_FILTER)
        if ps and self.maybe_save():
            self.settings.setValue("last_dir", os.path.dirname(ps[0]))
            self.session = Session()
            self.cur = -1
            self._loaded_path = None
            self.add_paths(ps)
            self.session.dirty = False
            self._update_title()

    def add_movie_dialog(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Add movies", self._dir(), MOVIE_FILTER)
        if ps:
            self.settings.setValue("last_dir", os.path.dirname(ps[0]))
            self.add_paths(ps, load_first=False)

    def open_downloader(self):
        from download_dialog import DownloadDialog
        out = self.settings.value("download_dir", os.path.join(os.path.expanduser("~"), "Downloads"))
        dlg = DownloadDialog(self, out)

        def got(files):
            self.settings.setValue("download_dir", dlg.dir.text())
            self.add_paths(files, load_first=True)
            self.load_clip(len(self.session.clips) - len(files), play=True)

        dlg.downloaded.connect(got)
        dlg.show()

    def remove_clip(self):
        if self.cur < 0:
            return
        old = self.cur
        del self.session.clips[self.cur]
        self._mark_dirty()
        n = len(self.session.clips)
        self.cur = -1
        self.refresh_list()
        if n:
            self._loaded_path = None
            self.load_clip(min(old, n - 1))
        else:
            self._loaded_path = None
            self.player.unload()

    # ================================================================ transport
    def _toggle_unit(self):
        self.unit_frames = not self.unit_frames
        self.settings.setValue("unitFrames", self.unit_frames)
        self._show_unit()

    def _show_unit(self):
        """Timeline labels, grid legend and playhead boxes: frames or seconds (both timelines)."""
        self.seq.set_unit_frames(self.unit_frames)
        self.timeline.set_unit_frames(self.unit_frames)
        self.unit_btn.setIcon(make_icon("unit_frames" if self.unit_frames else "unit_seconds"))
        self.unit_btn.setToolTip("Timeline labels: " + ("frames" if self.unit_frames else "seconds")
                                 + "\nClick to show " + ("seconds" if self.unit_frames else "frames"))

    def _show_loop_mode(self):
        self.loop_btn.setIcon(make_icon(self.loop_mode))
        self.loop_btn.setToolTip(f"Playback mode: {LOOP_TIPS[self.loop_mode]}\n"
                                 "Click to switch: Play once / Loop / Ping-pong")

    def _cycle_loop_mode(self):
        self.loop_mode = LOOP_MODES[(LOOP_MODES.index(self.loop_mode) + 1) % len(LOOP_MODES)]
        self.settings.setValue("loopMode", self.loop_mode)
        self._show_loop_mode()
        if self.player.playing and self.player.reverse and self.loop_mode != "pingpong":
            self.player.pause()                       # backwards only makes sense in ping-pong
        self.apply_loop()
        self.statusBar().showMessage(f"Playback mode: {LOOP_TIPS[self.loop_mode]}", 3000)

    def _at_sequence_end(self):
        segs = self._segments()
        return bool(segs) and self.cur == segs[-1][0] and self.player.ready \
            and self.player.frame >= self.player.range_end

    def toggle_play(self):
        if self.current_clip() is None or not self.player.ready:
            return
        if self.player.playing:
            self.player.pause()
            if self.player.reverse:                       # remember where, so Play can resume backwards
                self._rev_resume = (self.cur, self.player.frame)
            return
        segs = self._segments()
        if self.session.play_range and segs:
            g = self.seq.global_time()
            lo, hi = self._range_bounds()
            if not (lo <= g < hi):
                self._goto_segment(segs[0], play=True)   # parked outside the range: start at its beginning
                return
        if self.loop_mode != "loop" and self._at_sequence_end() and segs:
            self._goto_segment(segs[0], play=True)       # parked at the end: start over
            return
        if (self.loop_mode == "pingpong" and self.player.reverse
                and self._rev_resume == (self.cur, self.player.frame)):
            if self.player.play(reverse=True):            # resume a backwards run where it was paused
                return
        self.player.play()

    def _frame_of(self, t):
        return int(round(t * self.fps))

    def _seek_time(self, t):
        self.player.seek_frame(self._frame_of(t))

    def _step_bounds(self, clip):
        """First / last frame the arrow keys may reach inside the current clip: its in..out range,
        or the whole file while its local in/out timeline is open (so trims can be adjusted)."""
        last = self.player.nframes - 1
        if self.timeline.isVisible():
            return 0, last
        lo = self._frame_of(clip.in_pt) if clip.in_pt is not None else 0
        hi = self._frame_of(clip.out_pt) if clip.out_pt is not None else last
        return max(0, min(lo, last)), max(0, min(hi, last))

    def step_frames(self, n):
        """Left / Right: n frames forward / back, continuing into the next / previous clip."""
        clip = self.current_clip()
        if clip is None or not self.player.ready:
            return
        self.player.pause()
        lo, hi = self._step_bounds(clip)
        target = self.player.frame + n
        if not ((n > 0 and target > hi) or (n < 0 and target < lo)):
            self.player.seek_frame(target)
            return
        d = 1 if n > 0 else -1
        over = target - hi - 1 if d > 0 else lo - target - 1     # frames left over past the boundary
        j = self.cur + d
        while 0 <= j < len(self.session.clips) and not self.session.clips[j].exists:
            j += d
        if not (0 <= j < len(self.session.clips)):
            self.player.seek_frame(hi if d > 0 else lo)           # head / tail of the whole sequence
            return
        nxt = self.session.clips[j]
        fps = nxt.fps or self.fps
        if d > 0:
            t = (nxt.in_pt or 0.0) + over / fps
        else:                                                     # clamped to the file end by the player
            t = (nxt.out_pt if nxt.out_pt is not None else 1e9) - over / fps
        self.load_clip(j, play=False, start_t=max(t, 0.0))

    def step_clip(self, d):
        n = len(self.session.clips)
        if n:
            idx = (self.cur + d) % n
            seg = next((sg for sg in self._segments() if sg[0] == idx), None)
            if seg is not None:
                self._goto_segment(seg, play=self.player.playing)
            else:
                self.load_clip(idx, play=self.player.playing)

    def goto_edge(self, end):
        clip = self.current_clip()
        if clip is None or not self.player.ready:
            return
        self.player.pause()
        if end:
            f = self._frame_of(clip.out_pt) if clip.out_pt is not None else self.player.nframes - 1
        else:
            f = self._frame_of(clip.in_pt or 0.0)
        self.player.seek_frame(f)

    def toggle_mute(self):
        self.player.mute = not self.player.mute

    # ---- shared I / O / Alt+X keys: local in/out vs. global play range -----------------
    def _cursor_on_local(self):
        """True only when the clip's local timeline is visible and the mouse is over it."""
        tl = self.timeline
        if not tl.isVisible():
            return False
        return tl.rect().contains(tl.mapFromGlobal(QCursor.pos()))

    def key_in(self):
        self.set_in() if self._cursor_on_local() else self.set_play_start()

    def key_out(self):
        self.set_out() if self._cursor_on_local() else self.set_play_end()

    def key_clear(self):
        self.clear_in_out() if self._cursor_on_local() else self.clear_play_range()

    # ---- play range (global timeline) ------------------------------------------------
    def range_grow(self, d):
        """Ctrl+Up / Ctrl+Down: widen / narrow the play range by one clip on each side."""
        n = len(self.session.clips)
        if n < 1 or self.seq.total() <= 0:
            return
        eps = 0.5 / self.fps
        lo, hi = self._range_bounds()
        a = b = None
        for i in range(n):
            s, e = self.seq.start_of(i), self.seq.start_of(i) + self.seq.length_of(i)
            if a is None and e > lo + eps:
                a = i
            if s < hi - eps:
                b = i
        if a is None or b is None or b < a:
            a = b = max(self.cur, 0)
        a0, b0 = a, b
        cur = self.cur
        if d > 0:
            a, b = max(a - 1, 0), min(b + 1, n - 1)
        elif a0 <= cur <= b0:
            a, b = min(a + 1, cur), max(b - 1, cur)       # shrink towards the current clip
        else:
            a, b = a + 1, b - 1
            if a > b:
                a = b = (a0 + b0) // 2
        if (a, b) == (a0, b0) and self.session.play_range is not None:
            return
        if a == 0 and b == n - 1:
            self.session.play_range = None                # covers everything
        else:
            gs = self.seq.start_of(a)
            self.session.play_range = [gs, self.seq.start_of(b) + self.seq.length_of(b)]
        self._range_changed()
        if not self._playhead_in_range():
            seg = next(iter(self._segments()), None)
            if seg is not None:
                self._goto_segment(seg, play=self.player.playing)
    def range_nudge(self, d, seconds=0.5):
        """Ctrl+Shift+Up / Down: widen / narrow the play range by half a second on each side."""
        total = self.seq.total()
        if total <= 0 or self.current_clip() is None:
            return
        lo, hi = self._range_bounds()
        if d > 0 and lo <= 1e-6 and hi >= total - 1e-6:
            return                                   # already covers everything
        nlo = self.seq.snap_global(max(lo - d * seconds, 0.0), end=False)
        nhi = self.seq.snap_global(min(hi + d * seconds, total), end=True)
        if nhi - nlo < 1.0 / self.fps - 1e-9:
            return                                   # would vanish: keep what is there
        if nlo <= 1e-6 and nhi >= total - 1e-6:
            self.session.play_range = None           # covers everything again
        else:
            self.session.play_range = [None if nlo <= 1e-6 else nlo,
                                       None if nhi >= total - 1e-6 else nhi]
        self._range_changed()
        if not self._playhead_in_range():
            seg = next(iter(self._segments()), None)
            if seg is not None:
                self._goto_segment(seg, play=self.player.playing)

    def _range_bounds(self):
        """Effective (start, end) of the play range in global seconds (whole sequence if unset)."""
        total = self.seq.total()
        r = self.session.play_range
        lo = 0.0 if not r or r[0] is None else min(max(r[0], 0.0), total)
        hi = total if not r or r[1] is None else min(max(r[1], 0.0), total)
        return lo, hi

    def _range_for_view(self):
        r = self.session.play_range
        return tuple(r) if r else None

    def set_play_start(self):
        self._set_play_edge(0)

    def set_play_end(self):
        self._set_play_edge(1)

    def _set_play_edge(self, which):
        if self.current_clip() is None or not self.player.ready or self.seq.total() <= 0:
            return
        g = self.seq.global_time()
        lo, hi = self._range_bounds()
        r = list(self.session.play_range or [None, None])
        if which == 0:
            r[0] = g
            if g >= hi - 1e-6:
                r[1] = None                       # new start is past the old end: reopen the end
        else:
            g += 1.0 / self.fps                   # inclusive: the end line sits after the current frame
            r[1] = g
            if g <= lo + 1e-6:
                r[0] = None
        self.session.play_range = r
        self._range_changed()

    def drag_range(self, which, g):
        lo, hi = self._range_bounds()
        r = list(self.session.play_range or [None, None])
        min_len = 1.0 / self.fps
        if which == 0:
            g = min(g, hi - min_len)
        else:
            g = max(g, lo + min_len)
        g = max(g, 0.0)
        total = self.seq.total()
        r[which] = None if (which == 0 and g <= 1e-6) or (which == 1 and g >= total - 1e-6) else g
        self.session.play_range = r if (r[0] is not None or r[1] is not None) else None
        self._range_changed()

    def edit_edge(self, idx, which, frame):
        """Dragging a clip block's edge on the global timeline moves that clip's in / out point."""
        if not (0 <= idx < len(self.session.clips)):
            return
        c = self.session.clips[idx]
        if not (c.fps and c.duration):
            return
        fps = c.fps
        nfr = max(int(round(c.duration * fps)), 1)
        a = int(round((c.in_pt or 0.0) * fps))
        b = min(int(round(c.out_pt * fps)) if c.out_pt is not None else nfr - 1, nfr - 1)
        if which == "in":
            a = min(max(frame, 0), b)
            c.in_pt = a / fps if a > 0 else None
        else:
            b = min(max(frame, a), nfr - 1)
            c.out_pt = b / fps if b < nfr - 1 else None
        self._clip_changed()

    def _drag_local(self, which, frame):
        """Dragging the in / out line on the clip's own timeline."""
        if self.cur >= 0:
            self.edit_edge(self.cur, which, frame)

    def range_to_clip(self, d):
        """Ctrl+Right / Ctrl+Left: make the play range match a clip; repeat to walk through the clips."""
        n = len(self.session.clips)
        if not n or self.seq.total() <= 0:
            return
        eps = 0.5 / self.fps
        r = self.session.play_range
        idx = None
        if r and r[0] is not None and r[1] is not None:
            for i in range(n):
                gs = self.seq.start_of(i)
                if abs(r[0] - gs) < eps and abs(r[1] - (gs + self.seq.length_of(i))) < eps:
                    idx = (i + d) % n
                    break
        if idx is None:
            idx = max(self.cur, 0)
        gs = self.seq.start_of(idx)
        self.session.play_range = [gs, gs + self.seq.length_of(idx)]
        self._range_changed()
        seg = next((sg for sg in self._segments() if sg[0] == idx), None)
        if seg is not None and (idx != self.cur or not self._playhead_in_range()):
            self._goto_segment(seg, play=self.player.playing)

    def _playhead_in_range(self):
        lo, hi = self._range_bounds()
        return lo <= self.seq.global_time() < hi

    def clear_play_range(self):
        if self.session.play_range is not None:
            self.session.play_range = None
            self._range_changed()

    def _range_changed(self):
        self.seq.set_play_range(self._range_for_view())
        self.apply_loop()
        self._mark_dirty()

    def _segments(self, ignore_range=False):
        """Clips taking part in playback, in order: [(clip index, first frame, last frame)].

        Frames are inclusive media frames; None = the clip's own open start / end.
        """
        out = []
        ranged = bool(self.session.play_range) and not ignore_range
        lo, hi = self._range_bounds()
        for i, c in enumerate(self.session.clips):
            if not c.exists:
                continue
            if not ranged:
                out.append((i, None if c.in_pt is None else int(round(c.in_pt * (c.fps or self.fps))),
                            None if c.out_pt is None else int(round(c.out_pt * (c.fps or self.fps)))))
                continue
            if not (c.fps and c.duration):
                continue
            fps = c.fps
            gs, ge = self.seq.start_of(i), self.seq.start_of(i) + self.seq.length_of(i)
            s0, s1 = max(lo, gs), min(hi, ge)
            if s1 - s0 < 0.5 / fps:
                continue
            if s0 <= gs and s1 >= ge:                       # whole (trimmed) clip is inside
                out.append((i, None if c.in_pt is None else int(round(c.in_pt * fps)),
                            None if c.out_pt is None else int(round(c.out_pt * fps))))
                continue
            inf = int(round((c.in_pt or 0.0) * fps))
            a = inf + int(round((s0 - gs) * fps))
            b = max(inf + int(round((s1 - gs) * fps)) - 1, a)
            out.append((i, a, b))
        return out

    def _seg_time(self, seg):
        i, a, _b = seg
        c = self.session.clips[i]
        if a is None:
            return c.in_pt or 0.0
        return a / (c.fps or self.fps)

    def _goto_segment(self, seg, play):
        self.load_clip(seg[0], play=play, start_t=self._seg_time(seg))

    def apply_loop(self):
        """Give the player the current clip's frame range, and queue the clip that follows it.

        In "loop" mode playback wraps round over the play range: with several clips in range the
        follower (the next one, or the first one again after the last) is preloaded so the switch
        is gapless; with a single clip in range the player wraps by itself. In "play once" and
        "ping-pong" mode the last clip has no follower and the player stops at its end.
        """
        segs = self._segments()
        pos = next((k for k, sg in enumerate(segs) if sg[0] == self.cur), None)
        if pos is None:                                   # current clip is outside the range
            clip = self.current_clip()
            a = b = None
            if clip is not None:
                a = None if clip.in_pt is None else self._frame_of(clip.in_pt)
                b = None if clip.out_pt is None else self._frame_of(clip.out_pt)
            self.player.set_range(a, b, False)
            self.player.set_next(None)
            return
        _, a, b = segs[pos]
        single = len(segs) == 1
        wrap = self.loop_mode == "loop"           # once / ping-pong: no wrap round at the end
        last = pos == len(segs) - 1
        self.player.set_range(a, b, single and wrap)
        if self.player.reverse:                   # playing backwards: prepare the clip before this one
            self.player.set_next(None if pos == 0 else self._spec_for(segs[pos - 1], rev=True))
            return
        self.player.set_next(None if single or (last and not wrap)
                             else self._spec_for(segs[(pos + 1) % len(segs)]))

    def _spec_for(self, seg, rev=False):
        i, a, b = seg
        c = self.session.clips[i]
        fps = c.fps or self.fps
        return dict(path=c.path, in_t=None if a is None else a / fps,
                    out_t=None if b is None else b / fps, token=i, rev=rev)

    def _on_advanced(self, idx):
        """The player switched to the queued clip without a gap; follow along in the UI."""
        if not (0 <= idx < len(self.session.clips)):
            return
        clip = self.session.clips[idx]
        self.cur = idx
        self.session.current = idx
        self._loaded_path = clip.path
        self._pending = None
        self.fps = self.player.fps
        self.statusBar().showMessage(clip.path)
        self.apply_loop()

    # ================================================================ in / out
    def _frame_time(self):
        return self.player.frame / self.fps if self.player.ready else None

    def set_in(self):
        clip, t = self.current_clip(), self._frame_time()
        if clip is None or t is None:
            return
        clip.in_pt = t
        if clip.out_pt is not None and clip.out_pt < t:
            clip.out_pt = None
        self._clip_changed()

    def set_out(self):
        clip, t = self.current_clip(), self._frame_time()
        if clip is None or t is None:
            return
        clip.out_pt = t
        if clip.in_pt is not None and clip.in_pt > t:
            clip.in_pt = None
        self._clip_changed()

    def clear_in_out(self):
        clip = self.current_clip()
        if clip:
            clip.in_pt = clip.out_pt = None
            self._clip_changed()

    def _clip_changed(self):
        self._seq_sig = None
        self.apply_loop()
        self._mark_dirty()
        self._last_sig = None

    # ================================================================ scrubbing
    def _scrub_start(self):
        self._scrubbing = True
        self._resume_after_scrub = self.player.playing
        self.player.scrubbing = True
        self.player.pause()

    def _scrub(self, t):
        if self._pending is not None:
            self._pending = (t, self._pending[1])
        self._seek_time(t)

    def _seq_scrub(self, idx, t):
        """Scrub on the sequence timeline: may land in a different clip.

        Only the newest target counts. While a clip is still opening, further mouse moves just
        update the target; the newest one is applied the moment the open finishes, so a fast drag
        across many clips never queues up a pile of file opens.
        """
        self._scrub_target = (idx, t)
        self._drive_scrub()

    def _drive_scrub(self):
        tgt = self._scrub_target
        if tgt is None:
            return
        idx, t = tgt
        if not (0 <= idx < len(self.session.clips)):
            self._scrub_target = None
            return
        clip = self.session.clips[idx]
        # instant feedback from the scrub proxies; the exact frame replaces it once decoded
        self.player.preview(clip.path, t)
        loading = self._pending is not None
        if idx == self.cur and (loading or (self.player.ready and clip.path == self._loaded_path)):
            self._scrub(t)
            if not self._scrubbing:
                self._scrub_target = None
        elif loading:
            return                                  # applied from _on_file_loaded
        else:
            resume = (not self._scrubbing) and self._resume_after_scrub
            self.load_clip(idx, play=resume, start_t=t)
            if not self._scrubbing:
                self._scrub_target = None

    def _scrub_end(self):
        self._scrubbing = False
        if self._pending is None:
            self._scrub_target = None
        self.player.end_scrub()
        if self._resume_after_scrub:
            if self._pending is not None:
                self._pending = (self._pending[0], True)
            else:
                self.player.play()

    # ================================================================ tick
    def _tick(self):
        p = self.player
        clip = self.current_clip()
        t, dur = p.time_pos, p.duration
        if p.ready:
            self.fps = p.fps
        self.play_btn.setIcon(self._icon_pause if p.playing else self._icon_play)

        if clip is not None and p.ready and clip.path == self._loaded_path:
            if dur and clip.duration != dur:
                clip.duration = dur
            if clip.fps != self.fps:
                clip.fps = self.fps

        self._drain_probes()
        self._update_sequence_view(clip)
        self.seq.set_edit_index(self.cur if self.timeline.isVisible() else -1)
        self.seq.set_play_range(self._range_for_view())

        sig = (t, dur, self.fps, clip.in_pt if clip else None, clip.out_pt if clip else None)
        if sig != self._last_sig:
            self._last_sig = sig
            self.timeline.set_state(dur, t, clip.in_pt if clip else None, clip.out_pt if clip else None, self.fps)

    # ---- clip metadata for the sequence timeline ----------------------------------
    def _probe_missing(self):
        todo = [c.path for c in self.session.clips
                if c.exists and (c.fps is None or c.duration is None) and c.path not in self._probing]
        if not todo:
            return
        self._probing.update(todo)

        def job(paths):
            for p in paths:
                self._probe_q.put((p, self._probe_video(p)))

        threading.Thread(target=job, args=(todo,), daemon=True).start()

    def _drain_probes(self):
        while True:
            try:
                path, res = self._probe_q.get_nowait()
            except queue.Empty:
                return
            if res is None:
                continue
            fps, n = res
            for c in self.session.clips:
                if c.path == path:
                    if c.fps is None:
                        c.fps = fps
                    if c.duration is None:
                        c.duration = n / fps

    def _update_sequence_view(self, cur_clip):
        sig = tuple((c.path, c.in_pt, c.out_pt, c.duration, c.fps, c.exists) for c in self.session.clips)
        if sig != self._seq_sig:
            self._seq_sig = sig
            items = []
            for c in self.session.clips:
                known = bool(c.fps and c.duration)
                fps = c.fps or 24.0
                length = 0.0
                if known:
                    nfr = max(int(round(c.duration * fps)), 1)
                    a = int(round((c.in_pt or 0.0) * fps))
                    b = int(round(c.out_pt * fps)) if c.out_pt is not None else nfr - 1
                    length = max(min(b, nfr - 1) - a + 1, 1) / fps
                nfr = a = b = 0
                if known:
                    nfr = max(int(round(c.duration * fps)), 1)
                    a = int(round((c.in_pt or 0.0) * fps))
                    b = min(int(round(c.out_pt * fps)) if c.out_pt is not None else nfr - 1, nfr - 1)
                items.append(dict(name=c.name, in_t=c.in_pt, length=length, fps=c.fps,
                                  known=known, exists=c.exists, nfr=nfr, a=a, b=b))
            self.seq.set_clips(items)
            self.apply_loop()
            self._update_scrub_clips()
        if cur_clip is not None and self.player.ready and cur_clip.path == self._loaded_path:
            fps = self.fps
            local = (self.player.frame - int(round((cur_clip.in_pt or 0.0) * fps))) / fps
            self.seq.set_playhead(self.cur, local)
        elif cur_clip is None:
            self.seq.set_playhead(-1, 0.0)

    def _update_scrub_clips(self):
        """Tell the player which movies are in the session: it builds scrub proxies for them."""
        paths = [c.path for c in self.session.clips if c.exists]
        cur = self.current_clip()
        if cur is not None and cur.path in paths:      # the clip being looked at is built first
            paths.remove(cur.path)
            paths.insert(0, cur.path)
        self.player.set_scrub_clips(paths)

    # ---- export ----------------------------------------------------------------------------
    def export_movie(self):
        """File > Export as Movie: bake the session (clip trims applied) into one flat H.264 .mp4."""
        if getattr(self, "_export", None) is not None:
            return
        if not self.session.clips:
            QMessageBox.information(self, "Loop", "There is nothing to export: the session is empty.")
            return
        ignore_range = True
        if self.session.play_range:
            box = QMessageBox(QMessageBox.Question, "Export as Movie",
                              "A play range is set. What should be exported?", parent=self)
            b_rng = box.addButton("Play range only", QMessageBox.AcceptRole)
            b_all = box.addButton("Entire session", QMessageBox.AcceptRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is b_rng:
                ignore_range = False
            elif box.clickedButton() is not b_all:
                return
        segs = self._segments(ignore_range=ignore_range)
        specs = [(self.session.clips[i].path, a, b) for i, a, b in segs]
        skipped = sum(1 for c in self.session.clips if not c.exists)
        if not specs:
            QMessageBox.information(self, "Loop", "There are no playable clips to export.")
            return
        base = os.path.splitext(os.path.basename(self.session.path))[0] if self.session.path \
            else os.path.splitext(os.path.basename(specs[0][0]))[0]
        p, _ = QFileDialog.getSaveFileName(self, "Export as movie", os.path.join(self._dir(), base + ".mp4"),
                                           "MP4 movie (*.mp4)")
        if not p:
            return
        if not p.lower().endswith(".mp4"):
            p += ".mp4"
        if any(os.path.abspath(p) == os.path.abspath(s[0]) for s in specs):
            QMessageBox.warning(self, "Loop", "The export must not overwrite one of the session's own movies.")
            return
        self.player.pause()
        dlg = QProgressDialog("Exporting…", "Cancel", 0, 100, self)
        dlg.setWindowTitle("Export as Movie")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        th = _ExportThread(specs, p, self)
        th.progress.connect(lambda d, t: (dlg.setMaximum(max(t, 1)), dlg.setValue(d),
                                          dlg.setLabelText(f"Exporting…  frame {d} / {t}")))
        dlg.canceled.connect(th.cancel)
        th.finished_ok.connect(lambda err, cancelled: self._export_done(dlg, th, p, err, cancelled, skipped))
        self._export = th
        dlg.show()
        th.start()

    def _export_done(self, dlg, th, path, err, cancelled, skipped):
        dlg.close()
        th.wait()
        self._export = None
        if cancelled:
            self.statusBar().showMessage("Export cancelled.", 4000)
        elif err:
            QMessageBox.warning(self, "Loop", f"Export failed:\n{err}")
        else:
            note = f"\n({skipped} missing clip(s) were skipped.)" if skipped else ""
            self.statusBar().showMessage(f"Exported {path}", 8000)
            QMessageBox.information(self, "Loop", f"Exported:\n{path}{note}")

    def _seg_end_time(self, seg):
        i, a, b = seg
        c = self.session.clips[i]
        if b is None:
            return c.out_pt if c.out_pt is not None else 1e9    # clamped to the last frame by the player
        return b / (c.fps or self.fps)

    def _on_clip_end(self):
        """The player ran to the end of its range (forward) or to its start (backward), with no
        follower queued. What happens next depends on the playback mode."""
        segs = self._segments()
        if not segs:
            return
        if self.player.reverse:
            self._reverse_boundary()
            return
        pos = next((k for k, sg in enumerate(segs) if sg[0] == self.cur), None)
        last = pos is not None and pos == len(segs) - 1
        if last and self.loop_mode == "once":
            return                                              # played once: stay on the last frame
        if last and self.loop_mode == "pingpong":
            lo, hi = self.player.range_start, self.player.range_end
            if hi > lo:
                self.player.seek_frame(hi - 1)                  # (no doubled frame at the turn)
                if self.player.play(reverse=True):
                    return
            self._reverse_boundary()
            return
        nxt = segs[0] if pos is None else segs[(pos + 1) % len(segs)]
        self._goto_segment(nxt, play=True)

    def _reverse_boundary(self):
        """Backwards playback reached the start of the current clip: carry on in the previous clip,
        or turn round and play forward again at the very start of the sequence."""
        segs = self._segments()
        pos = next((k for k, sg in enumerate(segs) if sg[0] == self.cur), None)
        if pos is None:
            return
        if pos > 0:
            prev = segs[pos - 1]
            self.load_clip(prev[0], play=True, start_t=self._seg_end_time(prev), reverse=True)
            return
        lo, hi = self.player.range_start, self.player.range_end
        if hi > lo:
            self.player.seek_frame(lo + 1)                      # (no doubled frame at the turn)
        self.player.play()

    # ================================================================ drag & drop / close
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if len(paths) == 1 and paths[0].lower().endswith(".json"):
            if self.maybe_save():
                self.open_session(paths[0])
        elif paths:
            self.add_paths(paths, load_first=not self.session.clips)

    def closeEvent(self, e):
        if not self.maybe_save():
            e.ignore()
            return
        th = getattr(self, "_export", None)
        if th is not None:
            th.cancel()
            th.wait(10000)
        self.settings.setValue("geometry", self.saveGeometry())
        self.timer.stop()
        self.player.shutdown()
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Loop")
    theme.set_theme(str(QSettings("Loop", "Loop").value("theme", "light")))
    apply_theme(app, theme.name)
    win = MainWindow(sys.argv[1:])
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
