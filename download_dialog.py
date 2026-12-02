"""yt-dlp download + update dialog (non-blocking, QProcess based)."""
import re

from PySide6.QtCore import QProcess, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
)

import ytdlp

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class DownloadDialog(QDialog):
    downloaded = Signal(list)  # list[str] of finished file paths

    def __init__(self, parent, out_dir: str):
        super().__init__(parent)
        self.setWindowTitle("Download with yt-dlp")
        self.resize(640, 420)
        self._files: list[str] = []
        self._buf = ""
        self._proc: QProcess | None = None
        self._upd: QProcess | None = None

        self.url = QLineEdit()
        self.url.setPlaceholderText("Paste a YouTube (or other yt-dlp supported) URL")
        self.url.setClearButtonEnabled(True)
        self.dir = QLineEdit(out_dir)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        self.fmt = QComboBox()
        self.fmt.addItems(list(ytdlp.FORMATS))
        self.go = QPushButton("Download")
        self.go.setDefault(True)
        self.go.clicked.connect(self._start)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.version = QLabel("yt-dlp: …")
        self.update_btn = QPushButton("Update yt-dlp")
        self.update_btn.clicked.connect(self._update)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("URL"))
        lay.addWidget(self.url)
        row = QHBoxLayout()
        row.addWidget(QLabel("Save to"))
        row.addWidget(self.dir, 1)
        row.addWidget(browse)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Quality"))
        row.addWidget(self.fmt, 1)
        row.addWidget(self.go)
        lay.addLayout(row)
        lay.addWidget(self.bar)
        lay.addWidget(self.log, 1)
        row = QHBoxLayout()
        row.addWidget(self.version, 1)
        row.addWidget(self.update_btn)
        lay.addLayout(row)

        self._refresh_version()

    # ---- helpers -------------------------------------------------------
    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Download folder", self.dir.text())
        if d:
            self.dir.setText(d)

    def _say(self, text: str):
        self.log.appendPlainText(text)

    def _refresh_version(self):
        cmd = ytdlp.ytdlp_command()
        if not cmd:
            self.version.setText("yt-dlp: not installed (click Update to install it)")
            return
        p = QProcess(self)
        p.finished.connect(lambda *_: self.version.setText(
            "yt-dlp: " + bytes(p.readAllStandardOutput()).decode(errors="replace").strip()))
        p.start(cmd[0], cmd[1:] + ["--version"])

    # ---- download ------------------------------------------------------
    def _start(self):
        url = self.url.text().strip()
        if not url:
            return
        cmd = ytdlp.ytdlp_command()
        if not cmd:
            QMessageBox.warning(self, "yt-dlp", "yt-dlp is not installed. Click 'Update yt-dlp' to install it.")
            return
        self._files, self._buf = [], ""
        self.bar.setValue(0)
        self.go.setEnabled(False)
        self._say(f"> downloading {url}")
        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.MergedChannels)
        self._proc.readyRead.connect(self._read)
        self._proc.finished.connect(self._done)
        self._proc.errorOccurred.connect(lambda *_: self._say("Process error: could not start yt-dlp."))
        args = ytdlp.download_args(url, self.dir.text(), self.fmt.currentText())
        self._proc.start(cmd[0], cmd[1:] + args)

    def _read(self):
        self._buf += bytes(self._proc.readAll()).decode(errors="replace")
        *lines, self._buf = re.split(r"\r?\n|\r", self._buf)
        for line in lines:
            line = _ANSI.sub("", line).strip()
            if not line:
                continue
            if line.startswith("LOOPPROG"):
                m = re.search(r"([\d.]+)%", line)
                if m:
                    self.bar.setValue(int(float(m.group(1)) * 10))
            elif line.startswith("LOOPFILE "):
                self._files.append(line[9:].strip())
            else:
                self._say(line)

    def _done(self, code, _status):
        self._read()
        self.go.setEnabled(True)
        if code == 0 and self._files:
            self.bar.setValue(1000)
            self._say("Done.")
            self.downloaded.emit(self._files)
        else:
            self._say(f"Failed (exit code {code}). If YouTube changed something, try 'Update yt-dlp'. "
                      "Merging video+audio needs ffmpeg on PATH.")

    # ---- update --------------------------------------------------------
    def _update(self):
        cmd = ytdlp.update_command()
        self.update_btn.setEnabled(False)
        self._say("> " + " ".join(cmd))
        self._upd = QProcess(self)
        self._upd.setProcessChannelMode(QProcess.MergedChannels)
        self._upd.readyRead.connect(lambda: self._say(
            _ANSI.sub("", bytes(self._upd.readAll()).decode(errors="replace")).rstrip()))

        def finished(code, _s):
            self.update_btn.setEnabled(True)
            self._say("Update finished." if code == 0 else f"Update failed (exit code {code}).")
            self._refresh_version()

        self._upd.finished.connect(finished)
        self._upd.start(cmd[0], cmd[1:])
