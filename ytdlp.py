"""Helpers for locating, running and updating yt-dlp.

Preference order: the pip module (python -m yt_dlp), then a yt-dlp binary on
PATH. Updating uses pip for the module, `yt-dlp -U` for a standalone binary,
and falls back to installing via pip if neither exists.
"""
from __future__ import annotations

import importlib
import importlib.util
import shutil
import sys

FORMATS = {
    "Best (H.264 preferred, mp4)": [
        "-f", "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*+ba/b",
        "--merge-output-format", "mp4",
    ],
    "Best available": ["-f", "bv*+ba/b"],
    "1080p max (mp4)": [
        "-f", "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]",
        "--merge-output-format", "mp4",
    ],
    "720p max (mp4)": [
        "-f", "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]",
        "--merge-output-format", "mp4",
    ],
}


def has_module() -> bool:
    importlib.invalidate_caches()
    return importlib.util.find_spec("yt_dlp") is not None


def ytdlp_command() -> list[str] | None:
    if has_module():
        return [sys.executable, "-m", "yt_dlp"]
    exe = shutil.which("yt-dlp")
    return [exe] if exe else None


def update_command() -> list[str]:
    if has_module():
        return [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"]
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe, "-U"]
    return [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"]


def download_args(url: str, out_dir: str, fmt_label: str) -> list[str]:
    return [
        "--no-playlist",
        "--no-simulate",
        "--newline",
        "--progress",
        "--progress-template", "download:LOOPPROG %(progress._percent_str)s",
        "--print", "after_move:LOOPFILE %(filepath)s",
        *FORMATS.get(fmt_label, FORMATS["Best available"]),
        "-P", out_dir,
        "-o", "%(title).150B [%(id)s].%(ext)s",
        url,
    ]
