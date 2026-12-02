"""Export a session as one flat, baked movie: H.264 video + AAC audio in an .mp4.

Every segment (a clip's in..out range, or the part of it inside the play range) is decoded,
conformed to the first clip's frame size / frame rate and encoded back to back. Clips of a
different size are letterboxed; clips of a different frame rate are repeated / dropped by time.
Clips without audio contribute silence, so picture and sound stay in sync.
"""
from __future__ import annotations

import os
from fractions import Fraction

import av
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter

from player import AUDIO_FRAME, AUDIO_RATE, _AudioLoader, _frame_to_qimage, _video_meta


class ExportCancelled(Exception):
    pass


class _Seg:
    def __init__(self, path, a, b):
        self.path, self.a, self.b = path, a, b


def _open_video(path):
    c = av.open(path)
    vs = next((x for x in c.streams if x.type == "video"), None)
    if vs is None:
        c.close()
        raise RuntimeError(f"No video stream in {os.path.basename(path)}")
    vs.thread_type = "AUTO"
    return c, vs


def _decode_range(c, vs, fps, start_s, a, b):
    """Yield (frame index, frame) for source frames a..b, ascending."""
    tb = vs.time_base
    if a > 0:
        c.seek(int((start_s + a / fps) / tb), stream=vs, backward=True)
    last = None
    for packet in c.demux(vs):
        try:
            frames = packet.decode()
        except av.error.FFmpegError:
            continue
        for f in frames:
            if f.pts is None:
                idx = a if last is None else last + 1
            else:
                idx = int(round((float(f.pts * tb) - start_s) * fps))
            if last is not None and idx <= last:
                continue
            last = idx
            if idx < a:
                continue
            if idx > b:
                return
            yield idx, f


def _pick_encoder():
    for name in ("libx264", "libopenh264", "h264_videotoolbox", "h264_nvenc", "h264_mf"):
        try:
            av.codec.Codec(name, "w")
            return name
        except Exception:
            continue
    raise RuntimeError("This PyAV build has no H.264 encoder (libx264).")


def export_movie(segments, out_path, progress=None, cancelled=None):
    """segments: [(path, first_frame|None, last_frame|None)] (inclusive source frames).

    progress(done, total) is called per output frame; cancelled() -> True aborts.
    """
    progress = progress or (lambda d, t: None)
    cancelled = cancelled or (lambda: False)
    if not segments:
        raise RuntimeError("Nothing to export.")

    # ---- pass 1: measure -------------------------------------------------------------
    segs, meta = [], []
    for path, a, b in segments:
        c, vs = _open_video(path)
        try:
            fps, n, start_s, par = _video_meta(c, vs)
            w, h = vs.codec_context.width, vs.codec_context.height
            has_audio = any(s.type == "audio" for s in c.streams)
        finally:
            c.close()
        a = 0 if a is None else max(int(a), 0)
        b = n - 1 if b is None else min(int(b), n - 1)
        if b < a:
            b = a
        segs.append(_Seg(path, a, b))
        meta.append(dict(fps=fps, start_s=start_s, par=par, w=w, h=h, audio=has_audio))

    W, H = meta[0]["w"] // 2 * 2, meta[0]["h"] // 2 * 2
    par0 = meta[0]["par"]
    F = Fraction(meta[0]["fps"]).limit_denominator(1001)
    Ff = float(F)
    n_out = []
    for s, m in zip(segs, meta):
        n_src = s.b - s.a + 1
        n_out.append(n_src if abs(m["fps"] - Ff) < 1e-3 else max(1, int(round(n_src * Ff / m["fps"]))))
    total = sum(n_out)
    want_audio = any(m["audio"] for m in meta)

    # ---- output ------------------------------------------------------------------------
    codec = _pick_encoder()
    tmp = out_path + ".part"
    out = av.open(tmp, "w", format="mp4", options={"movflags": "+faststart"})
    try:
        vstream = out.add_stream(codec, rate=F)
        vstream.width, vstream.height, vstream.pix_fmt = W, H, "yuv420p"
        opts = {"crf": "18", "preset": "fast", "profile": "high"} if codec == "libx264" else {}
        try:
            vstream.options = opts
        except Exception:
            pass
        if codec != "libx264":
            vstream.bit_rate = max(int(W * H * Ff * 0.12), 2_000_000)
        try:
            if par0 and abs(par0 - 1.0) > 1e-3:
                vstream.codec_context.sample_aspect_ratio = Fraction(par0).limit_denominator(1000)
            vstream.codec_context.colorspace = 1      # BT.709
        except Exception:
            pass
        astream = resampler = None
        if want_audio:
            astream = out.add_stream("aac", rate=AUDIO_RATE)
            astream.bit_rate = 192_000
            resampler = av.AudioResampler(format="fltp", layout="stereo", rate=AUDIO_RATE)

        state, canvas = {}, QImage(W, H, QImage.Format_RGB32)
        done = 0
        asamples = 0

        def push_audio(data, nsamp):
            nonlocal asamples
            af = av.AudioFrame(format="s16", layout="stereo", samples=nsamp)
            af.sample_rate = AUDIO_RATE
            plane = af.planes[0]
            plane.update(data + bytes(max(plane.buffer_size - len(data), 0)))
            af.pts = asamples
            af.time_base = Fraction(1, AUDIO_RATE)
            asamples += nsamp
            for fr in resampler.resample(af):
                for pkt in astream.encode(fr):
                    out.mux(pkt)

        def conform(f, par_c=1.0):
            """Decoded frame -> yuv420p BT.709 frame of exactly W x H."""
            if f.width == W and f.height == H:
                try:
                    cs = int(f.colorspace)
                    if cs not in (1, 5, 9):
                        cs = 1 if f.height >= 720 else 5
                    return f.reformat(format="yuv420p", src_colorspace=cs, dst_colorspace=1)
                except Exception:
                    return f.reformat(format="yuv420p")
            # different size: fit inside the output box (respecting pixel aspect), black bars
            dw = f.width * par_c
            sc = min(W * par0 / dw, H / f.height)
            tw = min(max(int(round(dw * sc / par0)) // 2 * 2, 2), W)
            th = min(max(int(round(f.height * sc)) // 2 * 2, 2), H)
            img = _frame_to_qimage(f, state, (tw, th))
            canvas.fill(QColor(0, 0, 0))
            qp = QPainter(canvas)
            qp.drawImage((W - tw) // 2, (H - th) // 2, img)
            qp.end()
            vf = av.VideoFrame(W, H, "bgra")
            pl = vf.planes[0]
            bpl, bits = canvas.bytesPerLine(), bytes(canvas.constBits())
            if pl.line_size == bpl:
                pl.update(bits[: pl.buffer_size].ljust(pl.buffer_size, b"\0"))
            else:
                buf = memoryview(pl)
                for y in range(H):
                    buf[y * pl.line_size: y * pl.line_size + W * 4] = bits[y * bpl: y * bpl + W * 4]
            return vf.reformat(format="yuv420p", dst_colorspace=1)

        # ---- pass 2: decode -> encode ----------------------------------------------------
        for s, m, nout in zip(segs, meta, n_out):
            c, vs = _open_video(s.path)
            pcm = b""
            if m["audio"] and want_audio:
                ld = _AudioLoader(s.path, m["start_s"])
                ld.run()                       # synchronously, in this thread
                pcm = bytes(ld.pcm)
            a0 = int(round(s.a / m["fps"] * AUDIO_RATE))
            fps = m["fps"]
            try:
                it = _decode_range(c, vs, fps, m["start_s"], s.a, s.b)
                cur, nxt = None, next(it, None)
                last_out, last_idx = None, None
                for j in range(nout):
                    if cancelled():
                        raise ExportCancelled()
                    k = s.a + min(int(j * fps / Ff + 1e-6), s.b - s.a)
                    while nxt is not None and nxt[0] <= k:
                        cur, nxt = nxt, next(it, None)
                    if cur is None and nxt is not None:
                        cur = nxt
                    if cur is not None and cur[0] != last_idx:
                        last_out, last_idx = conform(cur[1], m["par"]), cur[0]
                    if last_out is None:
                        raise RuntimeError(f"Could not decode {os.path.basename(s.path)}")
                    of = last_out
                    of.pts = done
                    of.time_base = Fraction(1, 1) / F
                    for pkt in vstream.encode(of):
                        out.mux(pkt)
                    if astream is not None:
                        u0 = int(round(j * AUDIO_RATE / Ff))
                        u1 = int(round((j + 1) * AUDIO_RATE / Ff))
                        n = u1 - u0
                        chunk = pcm[(a0 + u0) * AUDIO_FRAME:(a0 + u1) * AUDIO_FRAME]
                        push_audio(chunk.ljust(n * AUDIO_FRAME, b"\0"), n)
                    done += 1
                    if done % 4 == 0 or done == total:
                        progress(done, total)
            finally:
                c.close()
        for pkt in vstream.encode():
            out.mux(pkt)
        if astream is not None:
            for fr in resampler.resample(None):
                for pkt in astream.encode(fr):
                    out.mux(pkt)
            for pkt in astream.encode():
                out.mux(pkt)
        out.close()
        out = None
        os.replace(tmp, out_path)
    except BaseException:
        try:
            if out is not None:
                out.close()
        except Exception:
            pass
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
