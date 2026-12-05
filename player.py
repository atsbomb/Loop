"""PyAV + Qt playback engine (replaces libmpv).

Design
------
* A decoder thread owns the PyAV container. It decodes frames to QImages and
  stores them in a byte-budgeted LRU frame cache (``LOOP_CACHE_MB``, default
  1024). Frames are addressed by integer frame index, so everything is frame
  exact: stepping, scrubbing, in/out points and loops all work on the frame grid.
* The GUI thread never decodes. Its timer picks the frame for the current
  playback time from the cache and paints it (``VideoWidget``). While playing,
  the decoder runs a few frames ahead of the display position.
* Looping is done on the frame index (``a + (p - a) % length``), so loops are
  seamless once the loop range is cached (short review loops always are).
* Stepping backwards / scrubbing: a seek decodes from the previous keyframe and
  caches the last ``STILL_PREROLL`` frames before the target, so the next few
  backward steps are instant cache hits.
* Audio: the whole audio track is decoded once into a PCM buffer by a background
  thread and fed to a ``QAudioSink`` from the GUI timer, indexed by the same
  frame mapping as video (so audio loops and seeks exactly with the picture).
  Audio is muted at speeds other than 1x.
* Scrubbing across clips (the part that used to lag):
  - ``_ProxyStore`` decodes small, evenly spaced "proxy" frames of every clip of the
    session on a background thread. While scrubbing, the proxy frame nearest to the
    target is painted immediately (no file open, no decode) and replaced by the exact
    frame as soon as it has been decoded.
  - Clips that are left are *parked* (decoder, open file and exact-frame cache kept, up
    to ``LOOP_WARM_CLIPS``) instead of being closed, so scrubbing back into them is
    instant. A parked clip is re-opened if the file changed on disk meanwhile.
"""
from __future__ import annotations

import bisect
import os
import queue
import sys
import threading
import time
from collections import OrderedDict

import av
from PySide6.QtCore import QObject, QRectF, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

try:
    if os.environ.get("LOOP_NO_AUDIO"):
        raise ImportError("audio disabled by LOOP_NO_AUDIO")
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
    HAVE_AUDIO = True
except Exception:  # QtMultimedia missing or disabled -> silent playback
    HAVE_AUDIO = False

CACHE_BYTES = int(os.environ.get("LOOP_CACHE_MB", "1024")) * 1024 * 1024
AUDIO_SCRUB_DELAY = 0.6  # a clip opened while scrubbing starts decoding its audio only after this long
SCRUB_NEAR = 48        # while scrubbing, a not-yet-decoded frame is stood in for by a cached one this close
HOLD_TIMEOUT = 1.0     # seconds to wait for a preloaded next clip before falling back to a normal load
AHEAD = 12             # frames the decoder keeps ready beyond the display position
PLAY_BUFFER = 6        # frames that must be decoded after the current one before the clock starts
PLAY_START_TIMEOUT = 2.0   # ...but never wait longer than this (s)
PREFETCH_FRAMES = 30   # while stopped, the decoder reads this many frames ahead of the current one
PREFETCH_BYTES = 160 * 1024 * 1024   # ...as long as that stays within this much memory
REV_BLOCK = 32         # reverse playback: frames decoded per block (seek, then decode forward)
REV_AHEAD = 24         # reverse playback: frames kept decoded below the display position
STILL_PREROLL = 24     # frames converted & cached before a seek target
MAX_SKIP = 48          # decode-forward instead of re-seeking when the gap is this small
AUDIO_RATE = 48000
AUDIO_FRAME = 4        # bytes per sample frame (s16 stereo)
AUDIO_LOOKAHEAD = 0.12  # seconds of audio kept queued in the sink
AUDIO_MAX_SECONDS = 3600
AUDIO_PREWARM_DELAY_MS = 250   # a clip with audio is loaded: open the audio device this long after (idle, off the Play path)
AUDIO_DEBUG = bool(os.environ.get("LOOP_AUDIO_DEBUG"))   # print audio-device timings to stderr
NEXT_CACHE_BYTES = min(CACHE_BYTES, 512 * 1024 * 1024)  # budget of the preloaded next clip
MAX_WARM = max(0, int(os.environ.get("LOOP_WARM_CLIPS", "4")))      # clips kept open after leaving them
WARM_CACHE_BYTES = min(CACHE_BYTES, int(os.environ.get("LOOP_WARM_MB", "192")) * 1024 * 1024)  # per parked clip
PROXY_BYTES = int(os.environ.get("LOOP_PROXY_MB", "384")) * 1024 * 1024   # 0 disables the scrub proxies
PROXY_WIDTH = int(os.environ.get("LOOP_PROXY_WIDTH", "320"))        # width of a proxy frame in pixels
PROXY_MAX_SAMPLES = 160   # proxy frames kept per clip, at most (fewer when the session has many clips)
PROXY_MIN_SAMPLES = 24


def _adbg(msg):
    if AUDIO_DEBUG:
        print(f"[loop-audio] {msg}", file=sys.stderr, flush=True)


def resolve_range(a, b, n):
    """Resolve an optional inclusive [a, b] frame range against n frames."""
    a = 0 if a is None else max(0, min(a, n - 1))
    b = n - 1 if b is None else max(0, min(b, n - 1))
    return a, max(a, b)


def map_seq(start, a, b, loop, seq):
    """Frame index shown `seq` frames after starting at `start` (None = past the end)."""
    p = start + seq
    if p <= b:
        return p
    if not loop:
        return None
    return a + (p - a) % (b - a + 1)


# ====================================================================== display
class VideoWidget(QWidget):
    dragStarted = Signal()
    dragMoved = Signal(float)   # horizontal distance from the press point, as a fraction of the width
    dragEnded = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_x = None
        self._img = None
        self._par = 1.0
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.StrongFocus)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press_x = e.position().x()
            self.setFocus()
            self.dragStarted.emit()

    def mouseMoveEvent(self, e):
        if self._press_x is not None:
            self.dragMoved.emit((e.position().x() - self._press_x) / max(self.width(), 1))

    def mouseReleaseEvent(self, e):
        if self._press_x is not None and e.button() == Qt.LeftButton:
            self._press_x = None
            self.dragEnded.emit()

    def set_image(self, img: QImage | None, par: float = 1.0):
        self._img = img
        self._par = par or 1.0
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0))
        img = self._img
        if img is None or img.isNull():
            return
        iw, ih = img.width() * self._par, img.height()
        s = min(self.width() / iw, self.height() / ih)
        dw, dh = iw * s, ih * s
        target = QRectF((self.width() - dw) / 2, (self.height() - dh) / 2, dw, dh)
        # smooth when fitting/reducing, crisp pixels when magnifying a lot
        p.setRenderHint(QPainter.SmoothPixmapTransform, s < 2.0)
        p.drawImage(target, img)


# ======================================================================== cache
class _FrameCache:
    def __init__(self, limit_bytes):
        self._d: OrderedDict[int, QImage] = OrderedDict()
        self._bytes = 0
        self._limit = limit_bytes
        self._lock = threading.Lock()

    def get(self, idx):
        with self._lock:
            img = self._d.get(idx)
            if img is not None:
                self._d.move_to_end(idx)
            return img

    def put(self, idx, img):
        size = img.sizeInBytes()
        with self._lock:
            old = self._d.pop(idx, None)
            if old is not None:
                self._bytes -= old.sizeInBytes()
            self._d[idx] = img
            self._bytes += size
            while self._bytes > self._limit and len(self._d) > 1:
                _, ev = self._d.popitem(last=False)
                self._bytes -= ev.sizeInBytes()

    def nearest(self, idx, radius):
        """(frame index, image) of the cached frame closest to idx within radius, or None."""
        with self._lock:
            best = None
            for k in self._d:
                d = abs(k - idx)
                if d <= radius and (best is None or d < best[0]):
                    best = (d, k)
            return None if best is None else (best[1], self._d[best[1]])

    def set_limit(self, limit_bytes):
        with self._lock:
            self._limit = limit_bytes
            while self._bytes > self._limit and len(self._d) > 1:
                _, ev = self._d.popitem(last=False)
                self._bytes -= ev.sizeInBytes()

    def clear(self):
        with self._lock:
            self._d.clear()
            self._bytes = 0


def _stamp(path):
    """Identity of a file on disk (to notice a re-rendered movie), or None."""
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _frame_to_qimage(f, state, size=None):
    """Convert a decoded frame to a QImage (optionally scaled to size=(w, h)).

    `state` is a dict remembering whether passing the colorspace to swscale failed.
    """
    kw = {}
    if size is not None:
        kw["width"], kw["height"] = size
    if not state.get("cs_fail"):
        try:
            cs = int(f.colorspace)
            # 1=BT.709, 5=BT.601 (SMPTE170M), 9=BT.2020; 2/other = unspecified
            if cs not in (1, 5, 9):
                cs = 1 if f.height >= 720 else 5
            kw["src_colorspace"] = cs
        except Exception:
            state["cs_fail"] = True
    try:
        rf = f.reformat(format="bgra", **kw)
    except Exception:
        state["cs_fail"] = True
        kw.pop("src_colorspace", None)
        rf = f.reformat(format="bgra", **kw)
    pl = rf.planes[0]
    return QImage(memoryview(pl), rf.width, rf.height, pl.line_size,
                  QImage.Format_RGB32).copy()


def _video_meta(c, vs):
    """(fps, nframes, start_s, par) for an opened container/video stream."""
    rate = vs.average_rate or vs.guessed_rate
    fps = float(rate) if rate else 24.0
    if fps <= 0 or fps > 1000:
        fps = 24.0
    tb = vs.time_base
    start_s = float(vs.start_time * tb) if (vs.start_time is not None and tb) else 0.0
    if vs.duration is not None and tb:
        dur = float(vs.duration * tb)
    elif c.duration:
        dur = c.duration / 1_000_000.0
    else:
        dur = 0.0
    n = max(int(vs.frames) if vs.frames else int(round(dur * fps)), 1)
    sar = vs.sample_aspect_ratio or vs.codec_context.sample_aspect_ratio
    par = float(sar) if sar and float(sar) > 0 else 1.0
    return fps, n, start_s, par


def probe_video(path):
    """Cheap header read: (fps, nframes) or None. Safe to call from any thread."""
    try:
        c = av.open(path)
        try:
            vs = next((x for x in c.streams if x.type == "video"), None)
            if vs is None:
                return None
            fps, n, _, _ = _video_meta(c, vs)
            return fps, n
        finally:
            c.close()
    except Exception:
        return None


# ======================================================================== audio
class _AudioLoader(threading.Thread):
    """Decodes a file's first audio stream to s16 stereo PCM (index 0 = video start)."""

    def __init__(self, path, video_start_s, delay=0.0):
        super().__init__(daemon=True)
        self.path = path
        self.delay = delay
        self.go = threading.Event()   # set to start decoding without waiting out the delay
        self.video_start_s = video_start_s
        self.pcm = bytearray()
        self.cancelled = False
        self.started = False   # False while still waiting out the delay
        self.done = False

    def run(self):
        try:
            if self.delay > 0:
                self.go.wait(self.delay)
            if self.cancelled:
                return
            self.started = True
            c = av.open(self.path)
            st = next((s for s in c.streams if s.type == "audio"), None)
            if st is None:
                return
            res = av.AudioResampler(format="s16", layout="stereo", rate=AUDIO_RATE)
            limit = AUDIO_MAX_SECONDS * AUDIO_RATE * AUDIO_FRAME
            first = True
            skip = 0  # leading sample frames to drop (audio starts before the video)

            def feed(frames):
                nonlocal skip
                if frames is None:
                    return
                if not isinstance(frames, (list, tuple)):
                    frames = [frames]
                for o in frames:
                    data = bytes(o.planes[0])[: o.samples * AUDIO_FRAME]
                    if skip:
                        cut = min(len(data), skip * AUDIO_FRAME)
                        skip -= cut // AUDIO_FRAME
                        data = data[cut:]
                    self.pcm += data

            for packet in c.demux(st):
                if self.cancelled or len(self.pcm) > limit:
                    break
                for fr in packet.decode():
                    if first:
                        first = False
                        if fr.pts is not None:
                            n = int(round((float(fr.pts * st.time_base) - self.video_start_s) * AUDIO_RATE))
                            if n > 0:
                                self.pcm += bytes(n * AUDIO_FRAME)  # leading silence
                            else:
                                skip = -n
                    feed(res.resample(fr))
            if not self.cancelled:
                feed(res.resample(None))
            c.close()
        except Exception:
            pass
        finally:
            self.done = True



class _AudioWorker(QObject):
    """Lives in its own QThread and is the only code that touches the QAudioSink.

    Creating / starting a sink can block for hundreds of ms (device wake-up, Bluetooth, USB DACs, first use
    of the multimedia backend). Done on the GUI thread that froze the picture on the first frame. Here it
    can take as long as it likes: the picture clock never waits for it. Every chunk the GUI sends is stamped
    with the monotonic time at which it is due; chunks already late when the device finally runs are
    trimmed/dropped, so the sound joins in at the right position instead of lagging behind.
    """

    def __init__(self):
        super().__init__()
        self._sink = None
        self._io = None
        self._session = -1
        self._q = []                 # [[t_due, bytes], ...]
        self._timer = None

    # ---- (all slots below run in the worker thread) -------------------------------
    @Slot()
    def setup(self):
        self._timer = QTimer()          # no parent: it is created, used and destroyed in this thread only
        self._timer.setInterval(5)
        self._timer.timeout.connect(self._pump)

    def _make_sink(self):
        if self._sink is not None:
            return self._sink
        t0 = time.perf_counter()
        dev = QMediaDevices.defaultAudioOutput()
        if dev.isNull():
            return None
        fmt = QAudioFormat()
        fmt.setSampleRate(AUDIO_RATE)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        sink = QAudioSink(dev, fmt)
        sink.setBufferSize(AUDIO_RATE * AUDIO_FRAME // 4)
        self._sink = sink
        _adbg(f"sink created in {(time.perf_counter() - t0) * 1000:.0f} ms (audio thread)")
        return sink

    @Slot()
    def prewarm(self):
        try:
            if self._sink is not None:
                return
            sink = self._make_sink()
            if sink is None:
                return
            t0 = time.perf_counter()
            sink.setVolume(0.0)
            sink.start()
            sink.stop()
            _adbg(f"device warm-up start/stop in {(time.perf_counter() - t0) * 1000:.0f} ms (audio thread)")
        except Exception:
            pass

    @Slot(int, float)
    def begin(self, session, volume):
        self._session = session
        self._q.clear()
        self._io = None
        try:
            sink = self._make_sink()
            if sink is None:
                return
            sink.setVolume(volume)
            t0 = time.perf_counter()
            self._io = sink.start()
            _adbg(f"start() took {(time.perf_counter() - t0) * 1000:.0f} ms (audio thread)")
            if self._session == session and self._timer is not None:
                self._timer.start()
        except Exception:
            self._io = None

    @Slot(int)
    def end(self, session):
        if session != self._session:
            return                      # a newer begin() already superseded this one
        self._session = -1
        self._io = None
        self._q.clear()
        if self._timer is not None:
            self._timer.stop()
        try:
            if self._sink is not None:
                self._sink.stop()
        except Exception:
            pass

    @Slot(float)
    def set_volume(self, volume):
        try:
            if self._sink is not None:
                self._sink.setVolume(volume)
        except Exception:
            pass

    @Slot(int, float, object)
    def chunk(self, session, t_due, data):
        if session != self._session:
            return
        self._q.append([t_due, data])
        self._pump()

    def _pump(self):
        if self._io is None or self._sink is None:
            return
        try:
            q = self._q
            guard = 0
            while q and guard < 200:
                guard += 1
                free = self._sink.bytesFree() // AUDIO_FRAME
                if free < 256:
                    break
                t_due, data = q[0]
                lag = time.monotonic() - t_due
                if lag > 0.03:   # already late (device was busy opening): skip the part that is in the past
                    drop = min(len(data), int(lag * AUDIO_RATE) * AUDIO_FRAME)
                    data = data[drop:]
                    t_due += drop / AUDIO_FRAME / AUDIO_RATE
                    if not data:
                        q.pop(0)
                        continue
                n = min(len(data), free * AUDIO_FRAME)
                self._io.write(data[:n])
                if n < len(data):
                    q[0] = [t_due + n / AUDIO_FRAME / AUDIO_RATE, data[n:]]
                else:
                    q.pop(0)
        except Exception:
            pass

    @Slot()
    def shutdown(self):
        self.end(self._session)
        if self._timer is not None:
            self._timer.stop()
            self._timer = None          # destroyed here, in the audio thread
        self._sink = None


class _AudioLink(QObject):
    """GUI-side handle: signals that are delivered (queued) to the _AudioWorker in its thread."""
    prewarm = Signal()
    begin = Signal(int, float)
    end = Signal(int)
    chunk = Signal(int, float, object)
    volume = Signal(float)
    shutdown = Signal()

    def __init__(self):
        super().__init__()
        self.thread = QThread()
        self.thread.setObjectName("loop-audio")
        self.worker = _AudioWorker()
        self.worker.moveToThread(self.thread)
        q = Qt.QueuedConnection
        self.prewarm.connect(self.worker.prewarm, q)
        self.begin.connect(self.worker.begin, q)
        self.end.connect(self.worker.end, q)
        self.chunk.connect(self.worker.chunk, q)
        self.volume.connect(self.worker.set_volume, q)
        self.shutdown.connect(self.worker.shutdown, q)
        self.thread.started.connect(self.worker.setup, q)
        self.thread.start()

    def close(self):
        try:
            self.shutdown.emit()
            self.thread.quit()
            self.thread.wait(1500)
        except Exception:
            pass


# ======================================================================= decoder
class _Decoder(threading.Thread):
    """Owns the PyAV container; produces QImages into the frame cache."""

    def __init__(self, cache: _FrameCache, events: queue.SimpleQueue):
        super().__init__(daemon=True, name="loop-decoder")
        self.cache = cache
        self.events = events
        self._cmd = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._quit = False
        self.disp_seq = 0          # written by the GUI thread while playing
        self.nframes = 0
        self.fps = 24.0
        self._c = None
        self._vs = None
        self._tb = None
        self._start_s = 0.0
        self._iter = None
        self._iter_next = -1
        self._walk0 = None         # first frame decoded since the last seek (how far this walk has gone)
        self._kf = None            # sorted frame indices of the file's keyframes (None until indexed)
        self._kf_gen = 0
        self._stream = None
        self._pf = None            # idle read-ahead state (see _still / _prefetch_step)
        self._audio = None
        self._cs = {}

    # ---- commands (latest wins) ------------------------------------------
    def command(self, cmd):
        with self._lock:
            self._cmd = cmd
        self._wake.set()

    def _take(self):
        with self._lock:
            c, self._cmd = self._cmd, None
            return c

    def _pending(self):
        return self._cmd is not None or self._quit

    def quit(self):
        self._quit = True
        self._wake.set()

    # ---- thread loop -----------------------------------------------------
    def run(self):
        while not self._quit:
            cmd = self._take()
            if cmd is None:
                if self._stream is not None:
                    self._safe(self._stream_step)
                elif self._pf is not None:
                    self._safe(self._prefetch_step)
                else:
                    self._wake.wait(0.05)
                    self._wake.clear()
                continue
            kind = cmd[0]
            if kind != "still":
                self._pf = None
            if kind == "open":
                self._stream = None
                self._safe(self._open, cmd[1], cmd[2], cmd[3] if len(cmd) > 3 else 0.0)
            elif kind == "close":
                self._stream = None
                self.cache.clear()
                self._close()
            elif kind == "still":
                self._stream = None
                self._pf = None
                self._safe(self._still, cmd[1], cmd[2] if len(cmd) > 2 else STILL_PREROLL)
            elif kind == "stream":
                start, a, b, loop = cmd[1:5]
                rev = len(cmd) > 5 and bool(cmd[5])
                self._stream = dict(start=start, a=a, b=b, loop=loop, seq=0, rev=rev, lo=start + 1)
            elif kind == "idle":
                self._stream = None
        self._close()

    def _safe(self, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # keep the thread alive; report to the GUI
            self._stream = None
            self.events.put(("error", f"{type(e).__name__}: {e}"))

    # ---- open / close ----------------------------------------------------
    def _close(self):
        self._kf_gen += 1
        if self._audio is not None:
            self._audio.cancelled = True
            self._audio = None
        self._iter = None
        if self._c is not None:
            try:
                self._c.close()
            except Exception:
                pass
        self._c = self._vs = None

    def _open(self, path, gen, audio_delay=0.0):
        self._close()
        self.cache.clear()
        self.nframes = 0
        c = av.open(path)
        vs = next((x for x in c.streams if x.type == "video"), None)
        if vs is None:
            c.close()
            raise RuntimeError("no video stream in file")
        vs.thread_type = "AUTO"
        fps, n, start_s, par = _video_meta(c, vs)
        has_audio = any(x.type == "audio" for x in c.streams)
        self._c, self._vs, self._tb = c, vs, vs.time_base
        self._start_s, self.fps, self.nframes = start_s, fps, n
        self._iter, self._iter_next = None, -1
        self._index_keyframes(path, vs.index, fps, start_s)
        loader = None
        if has_audio:
            loader = _AudioLoader(path, start_s, audio_delay)
            loader.start()
            self._audio = loader
        cc = vs.codec_context
        self.events.put(("opened", gen, dict(path=path, fps=fps, nframes=n, par=par,
                                             width=cc.width, height=cc.height, audio=loader,
                                             start_s=start_s, has_audio=has_audio)))

    def _index_keyframes(self, path, stream_index, fps, start_s):
        """Background scan of the packet headers (no decoding) for the frame indices of the keyframes.
        Knowing them lets the decoder tell whether it may carry on from where it stopped (the target is in
        the same group of pictures) or has to seek."""
        self._kf = None
        self._kf_gen += 1
        gen = self._kf_gen

        def work():
            c = None
            try:
                c = av.open(path)
                vs = c.streams[stream_index]
                tb, kfs = vs.time_base, []
                for pkt in c.demux(vs):
                    if self._kf_gen != gen or self._quit:
                        return
                    if pkt.is_keyframe and pkt.pts is not None:
                        kfs.append(max(0, int(round((float(pkt.pts * tb) - start_s) * fps))))
                if self._kf_gen == gen:
                    self._kf = sorted(set(kfs))
            except Exception:
                pass
            finally:
                if c is not None:
                    c.close()

        threading.Thread(target=work, daemon=True, name="loop-kfindex").start()

    def _keyframe_before(self, idx):
        kf = self._kf
        if not kf:
            return None
        i = bisect.bisect_right(kf, idx) - 1
        return kf[i] if i >= 0 else 0

    # ---- frame production -------------------------------------------------
    def _frames(self):
        vs, tb, prev = self._vs, self._tb, -1
        for packet in self._c.demux(vs):
            try:
                frames = packet.decode()
            except av.error.FFmpegError:
                continue  # skip corrupt packets
            for f in frames:
                if f.pts is None:
                    fidx = prev + 1
                else:
                    fidx = int(round((float(f.pts * tb) - self._start_s) * self.fps))
                if fidx < 0 or fidx <= prev:
                    continue
                prev = fidx
                yield fidx, f

    def _open_iter(self, idx):
        # Seek (backwards) to the keyframe at or before the target. Aim half a frame before the target,
        # except when the target is a keyframe itself: then half a frame after, else the seek would land
        # in the previous group of pictures and decode a whole extra one.
        after = self._kf is not None and self._keyframe_before(idx) == idx
        t = max(idx + (0.5 if after else -0.5), 0.0) / self.fps + self._start_s
        try:
            self._c.seek(int(t / self._tb), stream=self._vs, backward=True, any_frame=False)
        except av.error.FFmpegError:
            self._c.seek(0)
        self._vs.codec_context.flush_buffers()
        self._iter = self._frames()
        self._iter_next = -1
        self._walk0 = None

    def _convert(self, f) -> QImage:
        return _frame_to_qimage(f, self._cs)

    def _still(self, idx, preroll):
        """Decode one frame for display; then, while nothing else is asked of us, read on a little
        (see _prefetch_step) so that pressing Play finds the following frames ready."""
        img = self._ensure(idx, preroll)
        if PREFETCH_FRAMES > 0 and img is not None and not self._pending():
            n = max(4, min(PREFETCH_FRAMES, PREFETCH_BYTES // max(img.sizeInBytes(), 1)))
            self._pf = dict(next=idx + 1, last=min(idx + n, self.nframes - 1), first=True)

    def _prefetch_step(self):
        """Idle read-ahead: one frame per call, so a new command is never kept waiting."""
        s = self._pf
        if s["next"] > min(s["last"], self.nframes - 1):
            self._pf = None
            return
        # the first call also parks the decoder right behind the current frame (force), so that playback
        # continues sequentially instead of seeking back to a keyframe and decoding a whole GOP
        img = self._ensure(s["next"], 0, force=s["first"])
        s["first"] = False
        if img is None:
            if not self._pending():
                self._pf = None
            return
        s["next"] += 1

    def _ensure(self, idx, preroll, force=False):
        """Make sure frame `idx` is in the cache. Returns the image, or None if aborted."""
        idx = max(0, min(idx, self.nframes - 1))
        img = self.cache.get(idx)
        if not force and img is not None and (preroll == 0 or idx == 0 or self.cache.get(idx - 1) is not None):
            return img
        # Carry on decoding forward instead of seeking back when that is no more work: when the target is
        # in the same group of pictures as the decoder's position (a walk aborted by a newer command is
        # resumed, not redone), else - without a keyframe index - when the gap is small.
        reuse = False
        if self._iter is not None and 0 <= self._iter_next <= idx:
            kf = self._keyframe_before(idx)
            if idx <= self._iter_next + MAX_SKIP:
                reuse = True                    # close: simply decode on (also across a keyframe)
            elif kf is not None:
                reuse = kf <= self._iter_next - 1
            else:
                walked = (self._iter_next - self._walk0) if self._walk0 is not None else 0
                reuse = idx <= self._iter_next + walked
        if not reuse:
            self._open_iter(idx)
        min_conv = idx - preroll
        last = None
        for fidx, f in self._iter:
            if self._walk0 is None:
                self._walk0 = fidx
            self._iter_next = fidx + 1
            last = (fidx, f)
            if self._pending():
                return None  # superseded by a newer command
            if fidx < min_conv:
                continue
            img = self._convert(f)
            self.cache.put(fidx, img)
            if fidx >= idx:
                if fidx != idx:
                    self.cache.put(idx, img)  # alias over timestamp gaps
                return img
        # ran out of frames: the file is shorter than estimated
        self._iter = None
        if last is None:
            return None
        lidx, lf = last
        img = self.cache.get(lidx)
        if img is None:
            img = self._convert(lf)
            self.cache.put(lidx, img)
        self.nframes = max(1, min(self.nframes, lidx + 1))
        self.cache.put(idx, img)
        return img

    def _stream_rev_step(self):
        """Reverse playback: decode blocks of frames downwards, ahead of the display position."""
        s = self._stream
        a, _b = resolve_range(s["a"], s["b"], self.nframes)
        at = s["start"] - self.disp_seq            # frame the display is at now
        if at < a or s["lo"] <= a:                  # finished, or everything below is decoded already
            self._stream = None
            return
        if s["lo"] <= at - REV_AHEAD:               # far enough ahead: wait for the display
            self._wake.wait(0.002)
            self._wake.clear()
            return
        hi = min(s["lo"] - 1, max(at, a))           # (the display may have overtaken the decoder)
        lo = max(a, hi - REV_BLOCK + 1)
        for i in range(lo, hi + 1):
            if self._ensure(i, 0) is None:
                if not self._pending():
                    self._stream = None
                return
        s["lo"] = lo

    def _stream_step(self):
        s = self._stream
        if s.get("rev"):
            return self._stream_rev_step()
        disp = self.disp_seq
        if s["seq"] < disp:
            s["seq"] = disp  # decoder fell behind the clock: skip ahead
        if s["seq"] - disp > AHEAD:
            self._wake.wait(0.002)
            self._wake.clear()
            return
        a, b = resolve_range(s["a"], s["b"], self.nframes)
        idx = map_seq(s["start"], a, b, s["loop"], s["seq"])
        if idx is None:
            self._stream = None
            return
        if self._ensure(idx, 0) is None and not self._pending():
            self._stream = None
            return
        s["seq"] += 1


# ================================================================== scrub proxies
class _Proxy:
    """Small, evenly spaced frames of one movie (frame index -> QImage)."""

    def __init__(self, stamp, fps, par, nframes):
        self.stamp = stamp
        self.fps = fps
        self.par = par
        self.nframes = nframes
        self.frames: dict[int, QImage] = {}
        self.idx: list[int] = []     # sorted keys of `frames`
        self.done = False


class _ProxyStore(threading.Thread):
    """Builds scrub proxies for every clip of the session on a background thread.

    Scrubbing across clips used to wait for the target file to be opened and decoded.
    With proxies the nearest sampled frame can be painted at once, and the exact frame
    replaces it when it arrives. Clips are decoded sequentially (so any codec works) but only
    every n-th frame is scaled down and kept; intra-only codecs skip the other packets
    entirely. Building pauses while the player is playing, so playback is never starved.
    """

    def __init__(self):
        super().__init__(daemon=True, name="loop-proxies")
        self._lock = threading.Lock()
        self._p: dict[str, _Proxy] = {}
        self._want: list[str] = []
        self._per_clip = PROXY_MAX_SAMPLES
        self._wake = threading.Event()
        self._quit = False
        self.hold = False          # True while playing: do not compete for the CPU

    # ---- GUI-thread API ------------------------------------------------------------
    def set_clips(self, paths):
        """Clips taking part in the session, most urgent first."""
        if PROXY_BYTES <= 0:
            return
        paths = list(dict.fromkeys(paths))
        with self._lock:
            self._want = paths
            for k in [k for k in self._p if k not in paths]:
                del self._p[k]
            for k in [k for k, v in self._p.items() if v.done and _stamp(k) != v.stamp]:
                del self._p[k]                      # re-rendered on disk: rebuild
            frame_bytes = max(PROXY_WIDTH * (PROXY_WIDTH * 9 // 16) * 4, 1)
            self._per_clip = max(PROXY_MIN_SAMPLES, min(PROXY_MAX_SAMPLES,
                                 PROXY_BYTES // (max(len(paths), 1) * frame_bytes)))
            for v in self._p.values():              # more clips than before: thin the old proxies
                if v.done and len(v.idx) > self._per_clip * 1.25:
                    step = -(-len(v.idx) // self._per_clip)
                    keep = v.idx[::step]
                    v.frames = {k: v.frames[k] for k in keep}
                    v.idx = keep
        self._wake.set()

    def invalidate_if_changed(self, path):
        with self._lock:
            v = self._p.get(path)
            if v is not None and v.done and _stamp(path) != v.stamp:
                del self._p[path]
        self._wake.set()

    def nearest(self, path, idx):
        """(frame index, image, par) of the proxy frame closest to idx, or None."""
        with self._lock:
            v = self._p.get(path)
            if v is None or not v.idx:
                return None
            return self._near(v, idx)

    def nearest_t(self, path, t):
        """Same, for media time t in seconds."""
        with self._lock:
            v = self._p.get(path)
            if v is None or not v.idx:
                return None
            return self._near(v, int(round(t * v.fps)))

    @staticmethod
    def _near(v, idx):
        i = bisect.bisect_left(v.idx, idx)
        cand = [v.idx[j] for j in (i - 1, i) if 0 <= j < len(v.idx)]
        k = min(cand, key=lambda x: abs(x - idx))
        return k, v.frames[k], v.par

    def quit(self):
        self._quit = True
        self._wake.set()

    # ---- worker ------------------------------------------------------------------------
    def _next(self):
        with self._lock:
            for path in self._want:
                v = self._p.get(path)
                if v is None and os.path.exists(path):
                    return path
        return None

    def run(self):
        while not self._quit:
            path = self._next()
            if path is None:
                self._wake.wait(0.25)
                self._wake.clear()
                continue
            try:
                self._build(path)
            except Exception:
                with self._lock:
                    v = self._p.get(path)
                    if v is None:               # unreadable: remember that, do not retry forever
                        v = self._p[path] = _Proxy(_stamp(path), 24.0, 1.0, 0)
                    v.done = True

    def _build(self, path):
        stamp = _stamp(path)
        c = av.open(path)
        try:
            vs = next((x for x in c.streams if x.type == "video"), None)
            cc = vs.codec_context if vs is not None else None
            if vs is None or not cc.width or not cc.height:
                with self._lock:
                    self._p[path] = _Proxy(stamp, 24.0, 1.0, 0)
                    self._p[path].done = True
                return
            vs.thread_type = "AUTO"
            fps, n, start_s, par = _video_meta(c, vs)
            w, h = cc.width, cc.height
            pw = max(2, min(PROXY_WIDTH, w) // 2 * 2)
            ph = max(2, int(round(pw * h / w)) // 2 * 2)
            prox = _Proxy(stamp, fps, par, n)
            with self._lock:
                self._p[path] = prox
            stride = max(1, -(-n // self._per_clip))
            tb, state = vs.time_base, {}
            prev, want_idx, seen, all_key, intra = -1, 0, 0, True, False

            def wanted():
                return not self._quit and path in self._want and self._p.get(path) is prox

            def handle(frames):
                nonlocal prev, want_idx
                for f in frames:
                    fidx = prev + 1 if f.pts is None else int(round((float(f.pts * tb) - start_s) * fps))
                    if fidx < 0 or fidx <= prev:
                        continue
                    prev = fidx
                    if fidx < want_idx:
                        continue
                    img = _frame_to_qimage(f, state, (pw, ph))
                    with self._lock:
                        prox.frames[fidx] = img
                        bisect.insort(prox.idx, fidx)
                    want_idx = fidx + stride

            for packet in c.demux(vs):
                if not wanted():
                    return
                while self.hold and wanted():
                    time.sleep(0.05)
                if seen < 12:                       # all-intra stream? then unwanted packets need no decode
                    seen += 1
                    all_key = all_key and packet.is_keyframe
                    intra = seen == 12 and all_key
                elif intra and packet.pts is not None and packet.is_keyframe:
                    if int(round((float(packet.pts * tb) - start_s) * fps)) < want_idx:
                        continue
                try:
                    frames = packet.decode()
                except av.error.FFmpegError:
                    continue
                handle(frames)
            prox.done = True
        finally:
            c.close()


# ========================================================================== slots
class _Slot:
    """One clip: a decoder thread, its frame cache and the metadata it reported."""

    def __init__(self, limit_bytes):
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self.cache = _FrameCache(limit_bytes)
        self.dec = _Decoder(self.cache, self.events)
        self.dec.start()
        self.gen = 0
        self.path = None
        self.ready = False
        self.fps = 24.0
        self.par = 1.0
        self.loader = None
        self.spec = None      # for the preloaded slot: what Player.set_next() asked for
        self.a = None         # preloaded slot: resolved range in frames (None = open)
        self.b = None
        self.stamp = None     # (mtime, size) of the file when it was opened
        self.info = None      # what the decoder reported when it opened the file
        self.audio_deferred = False   # parked before its delayed audio decode began

    def load(self, path, audio_delay=0.0):
        self.gen += 1
        self.path = path
        self.ready = False
        self.loader = None
        self.info = None
        self.audio_deferred = False
        self.stamp = _stamp(path)
        self.dec.command(("open", path, self.gen, audio_delay))

    def release(self):
        """Forget the clip and close its file."""
        self.gen += 1
        if self.loader is not None:
            self.loader.cancelled = True
        self.loader = None
        self.path = None
        self.spec = None
        self.ready = False
        self.info = None
        self.audio_deferred = False
        self.a = self.b = None
        self.dec.command(("close",))

    def start_frame(self):
        return resolve_range(self.a, self.b, max(self.dec.nframes, 1))[0]

    def stop(self):
        if self.loader is not None:
            self.loader.cancelled = True
        self.dec.quit()

    def shutdown(self):
        self.stop()
        self.dec.join(timeout=3)


# ========================================================================= player
class Player(QObject):
    loaded = Signal()
    finished = Signal()      # reached the end of the range with nothing queued after it
    advanced = Signal(object)  # switched seamlessly to the queued clip (its token)
    directionChanged = Signal()  # playing forward <-> backward (the follower to queue changes)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.widget = VideoWidget()
        self._slot = _Slot(CACHE_BYTES)        # clip being shown
        self._other = _Slot(NEXT_CACHE_BYTES)  # preloaded next clip
        self._warm: OrderedDict[str, _Slot] = OrderedDict()  # clips left behind but kept open (LRU)
        self._free: list[_Slot] = []           # released slots whose decoder thread is idle
        self._proxies = _ProxyStore()
        self._proxies.start()
        self._shown_px = None      # (path, frame) of the proxy frame on screen, if any

        self._cur = 0              # logical current frame
        self._shown = -1           # frame currently painted
        self._playing = False
        self._rev = False          # playing (or last played) backwards
        self._await_first = False
        self._stalled = False
        self._start = 0
        self._wall0 = 0.0
        self._speed = 1.0
        self._mute = False
        self._a = None
        self._b = None
        self._loop = False
        self._hold_t0 = None
        self.scrubbing = False   # set by the UI while the user drags a timeline

        self._alink = None         # _AudioLink (audio thread), created on first use
        self._a_on = False         # an audio session is running
        self._a_session = 0
        self._a_e = 0.0

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._timer.start(4)

    # ---- current-slot shortcuts ---------------------------------------------
    @property
    def _dec(self):
        return self._slot.dec

    @property
    def _cache(self):
        return self._slot.cache

    @property
    def ready(self):
        return self._slot.ready

    @property
    def path(self):
        return self._slot.path

    @property
    def fps(self):
        return self._slot.fps

    # ---- properties ------------------------------------------------------------
    @property
    def nframes(self):
        return self._dec.nframes if self.ready else 0

    @property
    def duration(self):
        return self.nframes / self.fps if self.ready else None

    @property
    def frame(self):
        return self._cur

    @property
    def time_pos(self):
        return self._cur / self.fps if self.ready else None

    @property
    def playing(self):
        return self._playing

    @property
    def reverse(self):
        """True while playing backwards (stays True after a backwards run stopped, until play())."""
        return self._rev

    @property
    def range_end(self):
        """Last frame of the playback range of the current clip."""
        return resolve_range(self._a, self._b, self.nframes)[1]

    @property
    def range_start(self):
        return resolve_range(self._a, self._b, self.nframes)[0]

    @property
    def speed(self):
        return self._speed

    @speed.setter
    def speed(self, v):
        v = float(v)
        if v == self._speed:
            return
        self._speed = v
        if self._playing:
            self._start_play(self._cur)

    @property
    def mute(self):
        return self._mute

    @mute.setter
    def mute(self, v):
        self._mute = bool(v)
        if self._alink is not None:
            self._alink.volume.emit(0.0 if self._mute else 1.0)

    # ---- API -----------------------------------------------------------------------
    def load(self, path):
        self.stop_playback()
        o = self._other
        pre = None
        if (o.spec is not None and o.spec.get("rev") and o.ready and o.path == path
                and o.stamp == _stamp(path)):
            pre = o                                   # the clip backwards playback was preparing
            self._other = self._claim_empty()
            self._other.cache.set_limit(NEXT_CACHE_BYTES)
        else:
            o.release()
        self._shown = -1   # the old picture stays up until the new first frame is ready
        self._cur = 0
        self._proxies.invalidate_if_changed(path)
        self._park(self._slot)            # keep the clip we leave open: scrubbing back is instant
        if pre is not None:
            pre.spec = None
            pre.a = pre.b = None
            pre.cache.set_limit(CACHE_BYTES)
            while True:
                try:
                    pre.events.get_nowait()
                except queue.Empty:
                    break
            pre.events.put(("opened", pre.gen, dict(pre.info, audio=pre.loader)))
            self._slot = pre
        else:
            self._slot = self._claim(path)

    def unload(self):
        self.stop_playback()
        self._other.release()
        self._park(self._slot)
        self._slot = self._claim_empty()
        for s in list(self._warm.values()):
            s.release()
            self._recycle(s)
        self._warm.clear()
        self._shown_px = None
        self.widget.set_image(None)

    def set_scrub_clips(self, paths):
        """The movies of the session (current first): builds their scrub proxies, drops the rest."""
        self._proxies.set_clips(paths)
        keep = set(paths)
        for k in [k for k in self._warm if k not in keep]:
            s = self._warm.pop(k)
            s.release()
            self._recycle(s)

    def preview(self, path, t):
        """Scrubbing feedback for a clip that is not decoded yet: paint the nearest proxy frame.

        `t` is media time in seconds. Nothing is painted for the clip that is loaded and ready:
        the tick already shows its exact or nearest cached frame.
        """
        if not self.scrubbing or (self.ready and path == self._slot.path):
            return
        hit = self._proxies.nearest_t(path, t)
        if hit is not None:
            self._show_proxy(path, *hit)

    # ---- warm clip pool --------------------------------------------------------------
    def _park(self, slot):
        """Keep a clip that is no longer current open (decoder + exact-frame cache)."""
        if slot.path is None:
            self._recycle(slot)
            return
        if not slot.ready or MAX_WARM <= 0:       # still opening, or pool disabled
            slot.release()
            self._recycle(slot)
            return
        ld = slot.loader
        if ld is not None and not ld.started and not ld.done:
            ld.cancelled = True                  # a clip merely scrubbed through: no audio decode
            ld.go.set()
            slot.loader = None
            slot.audio_deferred = True
        slot.cache.set_limit(WARM_CACHE_BYTES)
        prev = self._warm.pop(slot.path, None)
        if prev is not None and prev is not slot:
            prev.release()
            self._recycle(prev)
        self._warm[slot.path] = slot
        while len(self._warm) > MAX_WARM:
            _, old = self._warm.popitem(last=False)
            old.release()
            self._recycle(old)

    def _recycle(self, slot):
        slot.loader = None
        if len(self._free) < 2:
            self._free.append(slot)
        else:
            slot.stop()

    def _claim_empty(self):
        s = self._free.pop() if self._free else _Slot(CACHE_BYTES)
        s.cache.set_limit(CACHE_BYTES)
        return s

    def _claim(self, path):
        """The slot that will show `path`: a parked one if there is one, else a fresh open."""
        slot = self._warm.pop(path, None)
        if slot is not None and slot.stamp != _stamp(path):   # re-rendered on disk meanwhile
            slot.release()
            self._recycle(slot)
            slot = None
        if slot is None:
            slot = self._claim_empty()
            slot.load(path, AUDIO_SCRUB_DELAY if self.scrubbing else 0.0)
            return slot
        slot.cache.set_limit(CACHE_BYTES)
        if slot.audio_deferred:
            slot.audio_deferred = False
            if slot.info and slot.info.get("has_audio"):
                ld = _AudioLoader(path, slot.info["start_s"], AUDIO_SCRUB_DELAY if self.scrubbing else 0.0)
                ld.start()
                slot.loader = ld
        while True:                               # stale events from before it was parked
            try:
                slot.events.get_nowait()
            except queue.Empty:
                break
        # announce it exactly like a fresh open, so the GUI follows the usual path
        slot.events.put(("opened", slot.gen, dict(slot.info, audio=slot.loader)))
        return slot

    def set_range(self, a, b, loop):
        """Playback range in frames (inclusive, None = open end) and loop flag."""
        changed = (a, b, loop) != (self._a, self._b, self._loop)
        self._a, self._b, self._loop = a, b, bool(loop)
        if changed and self._playing:
            self._start_play(self._cur)

    def set_next(self, spec):
        """Queue the clip that follows the current one for gapless playback.

        spec = dict(path, in_t, out_t, token) with in/out in seconds (inclusive,
        None = open), or None for no follower. `advanced(token)` fires when the
        switch happens.
        """
        o = self._other
        if spec is None:
            if o.path is not None:
                o.release()
            return
        key = lambda d: (d["path"], d.get("in_t"), d.get("out_t"), bool(d.get("rev")))  # noqa: E731
        if o.spec is not None and key(o.spec) == key(spec):
            o.spec = spec
            return
        o.release()
        o.spec = spec
        self._load_other_if_possible()

    def _load_other_if_possible(self):
        o = self._other
        if o.spec is not None and o.path is None and self.ready:
            o.load(o.spec["path"])

    def seek_frame(self, idx):
        if not self.ready:
            return
        idx = max(0, min(int(idx), self.nframes - 1))
        self._cur = idx
        if self._playing:
            self._start_play(idx)
        else:
            # while scrubbing only the target frame is decoded; the stepping preroll is filled in afterwards
            self._dec.command(("still", idx, 0 if self.scrubbing else STILL_PREROLL))

    def end_scrub(self):
        """Scrub finished: release delayed audio and fill the preroll behind the parked frame."""
        self.scrubbing = False
        ld = self._slot.loader
        if ld is not None:
            ld.go.set()
        if self.ready and not self._playing:
            self._dec.command(("still", self._cur, STILL_PREROLL))

    def play(self, reverse=False):
        """Start playing (backwards if `reverse`). Returns False when there is nothing to play,
        i.e. reverse from the first frame of the range."""
        if not self.ready or self._playing:
            return False
        a, b = resolve_range(self._a, self._b, self.nframes)
        start = self._cur
        if reverse:
            start = min(max(start, a), b)
            if start <= a:
                return False
            flip, self._rev = not self._rev, True
        else:
            flip, self._rev = self._rev, False
            if not (a <= start <= b) or (start == b and not self._loop):
                start = a
        self._cur = start
        if flip:
            self.directionChanged.emit()            # the app queues the matching follower clip
        self._start_play(start)
        return True

    def pause(self):
        if not self._playing:
            return
        self.stop_playback()
        if self.ready:
            self._dec.command(("still", self._cur))

    def stop_playback(self):
        self._playing = False
        self._await_first = False
        self._stalled = False
        self._audio_stop()
        self._dec.command(("idle",))

    def shutdown(self):
        self._timer.stop()
        self._audio_stop()
        if self._alink is not None:
            self._alink.close()
            self._alink = None
        self._proxies.quit()
        slots = [self._slot, self._other, *self._warm.values(), *self._free]
        for s in slots:
            s.stop()
        for s in slots:
            s.dec.join(timeout=3)

    # ---- playback internals ------------------------------------------------------------
    def _start_play(self, start):
        self._audio_stop()
        a, b = resolve_range(self._a, self._b, self.nframes)
        if not (a <= start <= b):
            start = a
        self._start, self._cur = start, start
        self._hold_t0 = None
        if self._slot.loader is not None:
            self._slot.loader.go.set()
        self._playing = True
        self._await_first = True
        self._play_t0 = time.monotonic()
        self._stalled = False
        self._dec.disp_seq = 0
        self._dec.command(("stream", start, self._a, self._b, self._loop and not self._rev, self._rev))

    def _show(self, idx, img):
        self._shown = idx
        self._shown_px = None
        self.widget.set_image(img, self._slot.par)

    def _show_proxy(self, path, idx, img, par):
        if self._shown_px == (path, idx):
            return
        self._shown = -1
        self._shown_px = (path, idx)
        self.widget.set_image(img, par)

    def _show_nearest(self):
        """Scrubbing and the exact frame is not decoded yet: show the closest thing we have."""
        cur = self._cur
        near = self._cache.nearest(cur, SCRUB_NEAR)
        px = self._proxies.nearest(self.path, cur)
        if near is not None and (px is None or abs(near[0] - cur) <= abs(px[0] - cur)):
            if near[0] != self._shown:
                self._show(near[0], near[1])
        elif px is not None:
            self._show_proxy(self.path, *px)

    def _other_ready(self):
        o = self._other
        return (o.spec is not None and o.ready and o.cache.get(o.start_frame()) is not None)

    def _advance(self, now):
        """Current clip ran out. Returns 'swapped', 'hold' (next not decoded yet) or 'finish'."""
        o = self._other
        if o.spec is None or o.path is None:
            return "finish"
        if not self._other_ready():
            # Waiting for the follower. Never wait for long: give up so the app loads it the slow way.
            if self._hold_t0 is None:
                self._hold_t0 = now
            elif now - self._hold_t0 > HOLD_TIMEOUT:
                self._hold_t0 = None
                self._stalled = False
                o.release()
                return "finish"
            self._stalled = True
            return "hold"
        self._hold_t0 = None
        a, b = resolve_range(self._a, self._b, self.nframes)
        seg = (b - self._start + 1) / self.fps               # seconds of the finished segment
        # switch on the exact frame boundary (unless we had to wait for the next clip)
        t_b = now if self._stalled else self._wall0 + seg / self._speed
        self._stalled = False

        old, new = self._slot, o
        token = new.spec.get("token")
        self._slot, self._other = new, old
        old.release()
        old.cache.set_limit(NEXT_CACHE_BYTES)
        new.cache.set_limit(CACHE_BYTES)
        new.spec = None
        self._a, self._b, self._loop = new.a, new.b, False
        self._start = self._cur = new.start_frame()
        self._wall0 = t_b
        self._shown = -1
        if self._a_on:
            self._a_e -= seg                                   # audio timeline follows
        else:
            self._audio_start()
        self.advanced.emit(token)
        return "swapped"

    def _tick(self):
        self._proxies.hold = self._playing
        self._pump_events()
        if not self.ready:
            return
        n = self.nframes
        if self._cur >= n:  # file turned out shorter than estimated
            self._cur = n - 1
            if not self._playing:
                self._dec.command(("still", self._cur))
        if not self._playing:
            if self._cur != self._shown:
                img = self._cache.get(self._cur)
                if img is not None:
                    self._show(self._cur, img)
                elif self.scrubbing:   # exact frame still being decoded: show the closest cached / proxy one
                    self._show_nearest()
            return

        if self._await_first:
            img = self._cache.get(self._start)
            if img is None:
                return
            self._show(self._start, img)
            # Do not start the clock before the frames that follow are decoded: with the clock running
            # and the decoder still seeking, the picture would stall and then jump ahead to catch up.
            a, b = resolve_range(self._a, self._b, n)
            d = -1 if self._rev else 1
            need = min(PLAY_BUFFER, (self._start - a) if self._rev else (b - self._start))
            if (any(self._cache.get(self._start + d * i) is None for i in range(1, need + 1))
                    and time.monotonic() - self._play_t0 < PLAY_START_TIMEOUT):
                return
            self._await_first = False
            self._wall0 = time.monotonic()
            self._audio_start()      # asks the audio thread; never blocks the picture

        now = time.monotonic()
        for _ in range(3):  # a clip boundary may be crossed inside this tick
            n = self.nframes
            e = (now - self._wall0) * self._speed
            seq = int(e * self.fps)
            self._dec.disp_seq = seq
            a, b = resolve_range(self._a, self._b, n)
            if self._rev:
                idx = self._start - seq
                idx = idx if idx >= a else None
            else:
                idx = map_seq(self._start, a, b, self._loop, seq)
            if idx is not None:
                break
            r = "finish" if self._rev else self._advance(now)
            if r == "swapped":
                continue
            if r == "hold":  # keep the last frame up until the next clip is ready
                img = self._cache.get(b)
                if img is not None and self._shown != b:
                    self._show(b, img)
                return
            self._playing = False
            self._audio_stop()
            self._dec.command(("idle",))
            end = a if self._rev else b
            self._cur = end
            img = self._cache.get(end)
            if img is not None:
                self._show(end, img)
            else:
                self._dec.command(("still", end))
            self.finished.emit()
            return
        else:
            return
        if idx != self._shown:
            img = self._cache.get(idx)
            if img is not None:
                self._show(idx, img)
                self._cur = idx
        self._audio_feed(e, a, b)

    def _pump_events(self):
        for slot in (self._slot, self._other):
            while True:
                try:
                    ev = slot.events.get_nowait()
                except queue.Empty:
                    break
                if ev[0] == "opened":
                    if ev[1] != slot.gen:
                        continue  # stale: a newer load/release superseded it
                    info = ev[2]
                    slot.info = info
                    slot.fps, slot.par, slot.loader, slot.ready = info["fps"], info["par"], info["audio"], True
                    if slot is self._slot:
                        self._cur, self._shown = 0, -1
                        self.loaded.emit()
                        if info.get("has_audio"):
                            # Opening the audio device can take hundreds of ms (and blocks the GUI thread):
                            # do it now, while idle, not when the user presses Space.
                            QTimer.singleShot(AUDIO_PREWARM_DELAY_MS, self._audio_prewarm)
                        self._load_other_if_possible()
                    else:
                        self._begin_preload(slot)
                elif ev[0] == "error":
                    if slot is self._slot:
                        self.error.emit(ev[1])
                    else:
                        slot.release()  # next clip unusable: playback will finish instead
                        self.error.emit(ev[1])

    def _begin_preload(self, slot):
        sp = slot.spec
        if sp is None:
            return
        f = slot.fps
        slot.a = None if sp.get("in_t") is None else int(round(sp["in_t"] * f))
        slot.b = None if sp.get("out_t") is None else int(round(sp["out_t"] * f))
        slot.dec.disp_seq = 0
        if sp.get("rev"):          # preloaded for backwards playback: ready its last frames
            end = resolve_range(slot.a, slot.b, max(slot.dec.nframes, 1))[1]
            slot.dec.command(("stream", end, slot.a, slot.b, False, True))
        else:
            slot.dec.command(("stream", slot.start_frame(), slot.a, slot.b, False))

    # ---- audio ---------------------------------------------------------------------------
    def _audio_ok(self):
        return HAVE_AUDIO and abs(self._speed - 1.0) < 1e-6 and not self._rev   # no sound backwards

    def _has_audio(self):
        return self._slot.loader is not None or (
            self._other.spec is not None and self._other.loader is not None)

    def _audio_link(self):
        if self._alink is None:
            self._alink = _AudioLink()
        return self._alink

    def _audio_prewarm(self):
        """Idle-time warm-up (in the audio thread): create the sink and open/close the device once."""
        if self._playing or self._alink is not None or not self._audio_ok() or not self._has_audio():
            return
        try:
            self._audio_link().prewarm.emit()
        except Exception:
            pass

    def _audio_start(self):
        if not self._audio_ok() or not self._has_audio():
            return
        try:
            self._a_session += 1
            self._a_e = 0.0
            self._a_on = True
            self._audio_link().begin.emit(self._a_session, 0.0 if self._mute else 1.0)
        except Exception:
            self._a_on = False

    def _audio_stop(self):
        if self._a_on and self._alink is not None:
            self._alink.end.emit(self._a_session)
        self._a_on = False

    def _audio_source(self, p, a, b):
        """(pcm, media_seconds, seconds_until_boundary) for frame position p, or None."""
        cur = self._slot
        fps = self.fps
        if p < b + 1:
            m = p
        elif self._loop:
            m = a + (p - a) % (b - a + 1)
        else:
            o = self._other                       # continue into the queued clip
            if o.spec is None or not o.ready or o.loader is None:
                return None
            a2, b2 = resolve_range(o.a, o.b, o.dec.nframes)
            m2 = a2 / o.fps + (p - (b + 1)) / fps
            end2 = (b2 + 1) / o.fps
            if m2 >= end2:
                return None
            return o.loader.pcm, m2, end2 - m2
        pcm = cur.loader.pcm if cur.loader is not None else b""
        return pcm, m / fps, (b + 1 - m) / fps

    def _audio_feed(self, e, a, b):
        """Cut the audio for the next ~120 ms into 20 ms chunks and hand them to the audio thread, each
        stamped with the monotonic time it is due (never blocks)."""
        if not self._a_on or not self._audio_ok():
            return
        if self._a_e < e - 0.05:
            self._a_e = e          # the GUI stalled: skip the audio that is already in the past
        la = e + AUDIO_LOOKAHEAD
        guard = 0
        while self._a_e < la and guard < 64:
            guard += 1
            src = self._audio_source(self._start + self._a_e * self.fps, a, b)
            if src is None:
                break
            pcm, m_sec, rem = src
            n = max(1, int(min(0.02, rem, la - self._a_e + 0.02) * AUDIO_RATE))
            st = int(round(m_sec * AUDIO_RATE))
            data = bytes(pcm[st * AUDIO_FRAME:(st + n) * AUDIO_FRAME])
            if len(data) < n * AUDIO_FRAME:
                data += bytes(n * AUDIO_FRAME - len(data))
            self._alink.chunk.emit(self._a_session, self._wall0 + self._a_e, data)
            self._a_e += n / AUDIO_RATE
