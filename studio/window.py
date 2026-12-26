from bisect import bisect_right
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
)

from .actions import Tasks
from .audio import AudioTools
from .document import ROOT, clock
from .editor import Editor
from .jobs import Jobs
from .layout import Workspace
from .projects import Projects


class Studio(QMainWindow, Workspace, Editor, Projects, Tasks, AudioTools):
    def __init__(self, home=None):
        super().__init__()
        self.home = Path(home or QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
        self.home.mkdir(exist_ok=True, parents=True)
        self.recovery = self.home / "工作階段.shimu"
        self.clips = []
        self.index = -1
        self.sel = -1
        self.past = []
        self.future = []
        self.starts = []
        self.bad = {}
        self.syncing = False
        self.dirty = False
        self.loading = False
        self.project = None
        self.replay_end = None
        self.preferred_mode = 0
        self.pending_edits = False
        self.edit_timer = QTimer(self, interval=600, singleShot=True)
        self.edit_timer.timeout.connect(self.flush)
        self.auto_timer = QTimer(self, interval=950, singleShot=True)
        self.auto_timer.timeout.connect(self.autosave)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.jobs = Jobs(self)
        self.build()
        self.jobs.done.connect(self.finished)
        self.jobs.progress.connect(self.update_progress)
        self.player.setVideoSink(self.monitor.sink)
        self.player.mediaStatusChanged.connect(self.status)
        self.player.positionChanged.connect(self.position)
        self.player.playbackStateChanged.connect(self.play_icon)
        self.player.errorOccurred.connect(lambda _, text: self.notice("無法播放 · " + text))
        self.load_clips([], -1)
        screen = self.screen().availableGeometry()
        self.resize(min(1440, screen.width() - 32), min(900, screen.height() - 60))

    def notice(self, message):
        self.note.setText(message)
        self.note.setToolTip(message)

    def status(self, status):
        if status == QMediaPlayer.LoadedMedia and self.current and self.waiting_for_load:
            d = self.player.duration()
            path = self.current["path"]
            if self.player.source().toLocalFile() and Path(self.player.source().toLocalFile()) != Path(path):
                return
            self.waiting_for_load = False
            self.scrub.setRange(0, d)
            self.timeline.set_media(path, d)
            self.duration_label.setText(clock(d))
            self.refresh_info()
            start = min(d, self.current["position"])
            self.player.pause()
            self.player.setPosition(start)
            self.position(start)
        elif status == QMediaPlayer.EndOfMedia and self.loop.isChecked() and self.row:
            self.seek(self.row["start"])
            self.player.play()

    def fps(self):
        return float(self.player.metaData().value(QMediaMetaData.VideoFrameRate) or 30)

    def got_frame(self):
        if not self.current:
            return
        pix = QPixmap.fromImage(self.monitor.frame).scaled(
            90, 54, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        item = self.files.item(self.index)
        if item:
            item.setIcon(QIcon(pix))
        self.refresh_info()

    def refresh_info(self):
        if not self.current:
            return
        img = self.monitor.frame
        shape = "9:16  ·  1080 × 1920" if self.current["mode"] == 1 else f"{img.width()} × {img.height()}"
        self.info.setText(f"{shape}   /   {self.fps():.2f} fps" if not img.isNull() else "")

    def play_icon(self, state):
        self.play_btn.setText("\ue769" if state == QMediaPlayer.PlayingState else "\ue768")

    def frame_step(self, delta):
        self.player.pause()
        self.seek(max(0, self.player.position() + round(1000 / self.fps()) * delta))

    def toggle(self):
        if not self.current:
            return self.open_video()
        self.replay_end = None
        if self.player.isPlaying():
            self.player.pause()
        else:
            if self.loop.isChecked() and self.row:
                self.seek(self.row["start"])
            elif self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
                self.seek(0)
            self.player.play()

    def replay(self):
        if not self.row:
            return
        self.seek(self.row["start"])
        self.replay_end = self.row["end"]
        self.player.play()

    def toggle_guide(self, v):
        self.monitor.guides = v
        self.monitor.update()

    def adjust_zoom(self, d):
        self.zoom.setValue(self.zoom.value() + d)

    def seek(self, pos):
        if not self.current:
            return
        self.replay_end = None
        self.player.setPosition(pos)
        self.position(pos)

    def active_index(self, ms):
        i = bisect_right(self.starts, ms) - 1
        while 0 <= i < len(self.rows) and self.max_ends[i] > ms:
            if self.rows[i]["end"] > ms:
                return i
            i -= 1
        return -1

    def paint_sub(self):
        ms = self.player.position()
        i = self.active_index(ms)
        self.monitor.show_row(self.current, self.rows[i] if i >= 0 else None, ms)

    def position(self, ms):
        if not self.current or self.loading:
            return
        if self.player.isPlaying() and self.row:
            if self.loop.isChecked() and ms >= self.row["end"]:
                self.seek(self.row["start"])
                return
            if self.replay_end and ms >= self.replay_end:
                self.replay_end = None
                self.player.pause()
                self.seek(self.row["start"])
                return
        self.current["position"] = ms
        self.timeline.set_position(ms)
        if not self.scrub.isSliderDown():
            self.scrub.setValue(ms)
        self.time_label.setText(clock(ms))
        i = self.active_index(ms)
        if i >= 0 and i != self.sel and not self.syncing and not self.loop.isChecked() and not self.jobs.proc:
            self.select(i)
        self.paint_sub()

    def keyPressEvent(self, event):
        if not event.modifiers() and not isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            cmds = {
                Qt.Key_Space: self.toggle,
                Qt.Key_Left: lambda: self.frame_step(-1),
                Qt.Key_Right: lambda: self.frame_step(1),
            }
            if event.key() in cmds:
                cmds[event.key()]()
                return
        super().keyPressEvent(event)

    def guide(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT / "拾幕使用指南.txt")))

    def about(self):
        QMessageBox.information(
            self,
            "關於拾幕",
            "拾幕 Studio  1.2\nWindows 桌面字幕工作站\nWhisper · Demucs · Ollama · FFmpeg\n\n專案保留字幕、鎖定狀態、背景詞彙與音訊設定。原片另行保留。",
        )

    def closeEvent(self, event):
        if self.jobs.proc:
            if not self.ask("取消目前工作", "仍有工作進行中，要取消工作並準備關閉視窗嗎？"):
                event.ignore()
                return
            self.jobs.shutdown()
        if not self.confirm():
            event.ignore()
            return
        if self.clips:
            self.autosave()
        self.auto_timer.stop()
        self.timeline.shutdown()
        self.stop_tracks()
        self.loading = True
        self.player.stop()
        self.player.setSource(QUrl())
        self.player.setVideoSink(None)
        event.accept()
