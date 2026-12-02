"""Loop session model.

A session is a small JSON file that *references* movies by path. Movies are
never embedded. Each clip stores an absolute path plus a path relative to the
session file, so a project folder can be moved/shared and still resolve.

In/out semantics: `in` is the time of the first included frame and `out` is the
time of the last included frame (both inclusive), in seconds.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

SESSION_VERSION = 3


@dataclass
class Clip:
    path: str
    in_pt: float | None = None
    out_pt: float | None = None
    duration: float | None = None  # filled in once the file has been opened
    fps: float | None = None

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def exists(self) -> bool:
        return os.path.exists(self.path)


class Session:
    def __init__(self) -> None:
        self.clips: list[Clip] = []
        self.path: str | None = None
        # play range on the global timeline, in seconds: [start, end]; either may be None (open)
        self.play_range: list | None = None
        self.current: int = 0
        self.dirty: bool = False

    # ---- serialisation -------------------------------------------------
    def to_dict(self, session_path: str | None = None) -> dict:
        base = os.path.dirname(os.path.abspath(session_path)) if session_path else None
        clips = []
        for c in self.clips:
            entry: dict = {"path": os.path.abspath(c.path)}
            if base:
                try:
                    entry["relpath"] = os.path.relpath(c.path, base).replace(os.sep, "/")
                except ValueError:  # different drive on Windows
                    pass
            entry["in"] = None if c.in_pt is None else round(c.in_pt, 6)
            entry["out"] = None if c.out_pt is None else round(c.out_pt, 6)
            if c.duration is not None:
                entry["duration"] = round(c.duration, 6)
            if c.fps is not None:
                entry["fps"] = round(c.fps, 6)
            clips.append(entry)
        return {
            "loop_session": SESSION_VERSION,
            "play_range": self.play_range,
            "current": self.current,
            "clips": clips,
        }

    def save(self, path: str) -> None:
        path = os.path.abspath(path)
        data = json.dumps(self.to_dict(path), indent=2)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, path)
        self.path = path
        self.dirty = False

    @classmethod
    def load(cls, path: str) -> "Session":
        path = os.path.abspath(path)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "clips" not in data:
            raise ValueError("Not a Loop session file (no 'clips').")
        base = os.path.dirname(path)
        s = cls()
        s.path = path
        pr = data.get("play_range")      # older sessions had "loop_mode"; it is ignored now
        if isinstance(pr, (list, tuple)) and len(pr) == 2:
            s.play_range = [None if v is None else float(v) for v in pr]
            if s.play_range == [None, None]:
                s.play_range = None
        s.current = int(data.get("current", 0))
        for e in data["clips"]:
            p = e.get("path", "")
            rel = e.get("relpath")
            if not os.path.exists(p) and rel:
                cand = os.path.normpath(os.path.join(base, rel))
                if os.path.exists(cand):
                    p = cand
            s.clips.append(Clip(p, e.get("in"), e.get("out"), e.get("duration"), e.get("fps")))
        return s
