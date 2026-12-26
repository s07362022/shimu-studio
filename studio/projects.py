from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QUrl
from PySide6.QtWidgets import QFileDialog, QListWidgetItem, QMessageBox

from .document import FORMATS, ROOT, clip, dump, import_srt, load, switch_mode, write

VIDEO_FILTER = "影片 (" + " ".join("*" + s for s in FORMATS) + ")"


class Projects:
    def changed(self):
        self.dirty = True
        self.save_state.setText("編輯中…")
        self.auto_timer.start()
        self.update_history()

    def update_history(self):
        for w, a, state in [(self.undo_btn, "復原", self.past), (self.redo_btn, "重做", self.future)]:
            w.setEnabled(bool(state))
            self.actions[a].setEnabled(bool(state))

    def remember_recent(self, path):
        lst = [str(path)] + [p for p in self.recent() if p != str(path)]
        try:
            write(self.home / "recent.txt", "\n".join(lst[:10]))
        except OSError:
            pass

    def recent(self):
        try:
            return (self.home / "recent.txt").read_text(encoding="utf8").splitlines()
        except OSError:
            return []

    def list_recent(self):
        m = self.recent_menu
        m.clear()
        for p in self.recent():
            m.addAction(p, lambda checked=False, path=p: self.open_project(path))
        if not m.actions():
            m.addAction("尚無紀錄").setEnabled(False)

    def save_to(self, path):
        self.commit_time()
        path = Path(path)
        if path.suffix.lower() != ".shimu":
            raise ValueError("請以 .shimu 副檔名儲存")
        self.flush()
        write(path, dump(self.clips, self.index))
        self.project = path
        self.dirty = False
        self.auto_timer.stop()
        self.remember_recent(path)
        self.autosave()
        self.save_state.setText("✓  專案已儲存")
        self.setWindowTitle(f"{path.stem}  —  拾幕 Studio")

    def autosave(self):
        self.auto_timer.stop()
        if not self.clips:
            return
        try:
            write(self.recovery, dump(self.clips, self.index))
            self.restore_btn.show()
            self.save_state.setText("✓  已備份至本機" if self.dirty else "✓  專案已儲存")
        except OSError as exc:
            self.save_state.setText("草稿備份失敗，請另存專案")
            self.notice(str(exc))

    def save(self, as_new=False):
        if not self.current:
            return False
        self.commit_time()
        path = self.project
        if not path or as_new:
            name = Path(self.current["path"]).stem
            path = QFileDialog.getSaveFileName(
                self, "儲存專案", str(ROOT / "output" / (name + ".shimu")), "拾幕專案 (*.shimu)"
            )[0]
            if not path:
                return False
        try:
            self.save_to(path)
            return True
        except (OSError, ValueError, RuntimeError) as exc:
            self.error(exc)
        return False

    def confirm(self):
        self.commit_time()
        self.flush()
        if not self.dirty or not self.clips:
            return True
        self.player.pause()
        box = QMessageBox(QMessageBox.Question, "儲存專案", "要先儲存目前的字幕專案嗎？", parent=self)
        yes = box.addButton("儲存", QMessageBox.AcceptRole)
        no = box.addButton("不另存", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(yes)
        box.exec()
        if box.clickedButton() == yes:
            return self.save()
        return box.clickedButton() == no

    def new(self):
        if not self.jobs.proc and self.confirm():
            self.load_clips([], -1)

    def recover(self):
        if self.recovery.exists():
            self.open_project(self.recovery)
        else:
            self.notice("目前沒有可還原的工作階段")

    def open_project(self, path=None):
        if self.jobs.proc:
            return
        if not path:
            path = QFileDialog.getOpenFileName(self, "開啟專案", str(ROOT / "output"), "拾幕專案 (*.shimu)")[
                0
            ]
        if not path:
            return
        try:
            path = Path(path)
            if not self.confirm():
                return
            clips, i = load(path)
            relinked = False
            for c in clips:
                original = Path(c["path"])
                if not original.is_absolute() or not original.is_file():
                    p = QFileDialog.getOpenFileName(
                        self, "請重新指定影片  " + original.name, str(path.parent), VIDEO_FILTER
                    )[0]
                    if not p:
                        return
                    c["path"] = p
                    relinked = True
            self.load_clips(clips, i)
            if path != self.recovery:
                self.project = path
                self.remember_recent(path)
                self.setWindowTitle(path.stem + "  —  拾幕 Studio")
            if relinked or path == self.recovery:
                self.changed()
            self.notice("已載入 " + path.name)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            self.error(e)

    def load_clips(self, clips, i):
        self.auto_timer.stop()
        self.edit_timer.stop()
        self.player.stop()
        self.project = None
        self.index = -1
        self.clips = clips
        self.dirty = False
        self.save_state.clear()
        self.setWindowTitle("拾幕 Studio   —   影片上字幕")
        with QSignalBlocker(self.files):
            self.files.clear()
            for c in clips:
                self.add_item(c)
        self.activate(i)

    def add_item(self, c):
        item = QListWidgetItem(Path(c["path"]).name, self.files)
        item.setToolTip(c["path"])

    def activate(self, i):
        if self.jobs.proc or i >= len(self.clips) or i < -1:
            return
        self.flush()
        self.player.pause()
        self.loading = True
        self.player.setPosition(0)
        self.waiting_for_load = bool(i >= 0)
        self.index = i
        self.player.setSource(QUrl())
        self.monitor.clear()
        self.timeline.set_media("", 0)
        self.zoom.setValue(0)
        self.loop.setChecked(False)
        self.replay_end = None
        self.search.clear()
        self.past.clear()
        self.future.clear()
        self.update_history()
        with QSignalBlocker(self.files):
            self.files.setCurrentRow(i)
        c = self.current
        self.stack.setCurrentIndex(0 if c else 1)
        self.filename.setText(Path(c["path"]).name if c else "拾幕  Studio")
        self.filename.setToolTip(c["path"] if c else "")
        self.info.clear()
        self.time_label.setText("00:00:00.000")
        self.duration_label.setText("00:00:00.000")
        self.scrub.setRange(0, 0)
        self.sel = -1
        self.refresh()
        if c:
            self.player.setSource(QUrl.fromLocalFile(c["path"]))
            self.notice("可按「語音辨識」或載入 SRT" if not c["rows"] else f"已載入 {len(c['rows'])} 句")
        else:
            self.notice("將影片拖曳到視窗，或按 Ctrl + O 開啟影片")
        self.loading = False

    def remove(self):
        if not self.changing():
            return
        if not self.ask("移除影片", "移除此影片和它的字幕編輯內容？原始檔案會保留。"):
            return
        i = self.index
        self.clips.pop(i)
        with QSignalBlocker(self.files):
            self.files.takeItem(i)
        self.activate(min(i, len(self.clips) - 1))
        if self.clips:
            self.changed()
        else:
            self.dirty = False
            self.project = None

    def open_video(self):
        if self.jobs.proc:
            return
        paths = QFileDialog.getOpenFileNames(self, "匯入影片", "", VIDEO_FILTER)[0]
        if paths:
            self.import_files(paths)

    def import_files(self, paths):
        if self.jobs.proc:
            return
        paths = [Path(p).resolve() for p in paths if Path(p).is_file()]
        if not paths:
            return
        if len(paths) == 1 and paths[0].suffix.lower() == ".shimu":
            return self.open_project(paths[0])
        indices = []
        with QSignalBlocker(self.files):
            for path in paths:
                if path.suffix.lower() not in FORMATS:
                    continue
                i = next((n for n, c in enumerate(self.clips) if Path(c["path"]) == path), None)
                if i is None:
                    i = len(self.clips)
                    item = clip(path)
                    switch_mode(item, self.preferred_mode)
                    self.clips.append(item)
                    self.add_item(self.clips[-1])
                    self.changed()
                indices.append(i)
        if indices:
            self.library.setCurrentIndex(0)
            self.activate(indices[0])
        subs = [p for p in paths if p.suffix.lower() == ".srt"]
        if len(subs) == 1 and len(indices) <= 1:
            self.open_srt(path=subs[0])
        elif not indices:
            self.notice("請匯入影片、單一 SRT 或 .shimu 專案")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.jobs.proc:
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.import_files([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()])
        event.acceptProposedAction()

    def open_srt(self, translated=False, path=None):
        if not self.changing():
            return
        if not path:
            path = QFileDialog.getOpenFileName(
                self, "載入字幕", str(Path(self.current["path"]).parent), "字幕 (*.srt)"
            )[0]
        if not path:
            return
        try:
            new = import_srt(path)
            if translated and len(new) != len(self.rows):
                raise ValueError("翻譯字幕須與原文句數相同，請先匯入原文。")
            differs = translated and any(abs(a["start"] - b["start"]) > 300 for a, b in zip(new, self.rows))
            if differs and not self.ask(
                "時間碼不同", "譯文時間與原文不同，要按句子順序配對並沿用原文時間嗎？"
            ):
                return
            if self.rows and not self.ask(
                "匯入字幕", "取代目前譯文？" if translated else "取代這部影片的原文與譯文？可按 Ctrl+Z 復原。"
            ):
                return
            self.remember()
            if translated:
                for a, b in zip(self.rows, new):
                    if not a.get("locked"):
                        a["tr"] = b["text"]
                        a.pop("review", None)
                        a["manual"] = True
                switch_mode(self.current, 2)
            else:
                self.current["rows"] = new
            self.refresh()
            self.pick(0)
            self.library.setCurrentIndex(1)
            self.notice(f"已匯入 {len(new)} 句")
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            self.error(e)
