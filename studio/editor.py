"""Editing commands shared by the timeline, property pane, shortcuts and menus."""

from bisect import bisect_right
from copy import deepcopy

from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QListWidgetItem

from .document import COLORS, FONTS, clock, merge, parse, problems, split, switch_mode


class Editor:
    @property
    def current(self):
        return self.clips[self.index] if 0 <= self.index < len(self.clips) else None

    @property
    def rows(self):
        return self.current["rows"] if self.current else []

    @property
    def row(self):
        return self.rows[self.sel] if 0 <= self.sel < len(self.rows) else None

    def changing(self):
        if self.current is None:
            self.notice("請先匯入影片")
            return False
        if self.jobs.proc:
            self.notice("請等工作結束，或先按取消工作")
            return False
        return True

    def remember(self, already=False):
        if not already:
            self.flush()
        if not self.current:
            return
        self.past.append((deepcopy(self.current), self.sel))
        del self.past[:-45]
        self.future.clear()
        self.changed()

    def flush(self):
        # A single-shot timer is already inactive when its timeout is delivered.
        if self.edit_timer.isActive() or self.pending_edits:
            self.pending_edits = False
            self.edit_timer.stop()
            self.refresh_list()
            self.changed()

    def on_text(self):
        if self.syncing or self.row is None:
            return
        self.player.pause()
        if not self.edit_timer.isActive():
            self.remember(True)
        self.row["text"] = self.source.toPlainText()
        value = self.translation.toPlainText()
        if self.row["tr"] != value:
            self.row["manual"] = bool(value.strip())
            self.row["tr"] = value
        self.row.pop("review", None)
        self.pending_edits = True
        self.edit_timer.start()
        self.timeline.set_rows(self.rows, self.sel)
        self.paint_sub()
        self.changed()

    def toggle_lock(self):
        if self.changing() and self.row:
            self.set_lock(self.sel)

    def set_lock(self, i):
        self.remember()
        row = self.rows[i]
        row["locked"] = not row.get("locked", False)
        if row["locked"]:
            row.pop("review", None)
        self.refresh_list()
        self.select(i)
        self.changed()

    def restore(self, src, dst):
        if not self.changing():
            return
        self.flush()
        if not src:
            return
        self.player.pause()
        dst.append((deepcopy(self.current), self.sel))
        self.clips[self.index], i = src.pop()
        self.refresh(i)
        self.changed()

    def undo(self):
        self.restore(self.past, self.future)

    def redo(self):
        self.restore(self.future, self.past)

    def set_mode(self, mode):
        self.preferred_mode = mode
        if not self.current:
            self.sync_controls()
            self.notice("已設定匯入影片時的工作模式")
            return
        if self.changing():
            self.remember()
            c = self.current
            switch_mode(c, mode)
            self.sync_controls()
            self.refresh_list()
            self.paint_sub()
            self.notice(
                [
                    "長片校稿 · 點選時間軸或字幕清單即可編輯",
                    "短影音 · 9:16 置中裁切，安全框不會匯出",
                    "雙語課程 · 可載入譯文 SRT，或在右側翻譯",
                ][mode]
            )
        else:
            self.sync_controls()

    def change(self, k, v):
        if self.syncing or not self.changing() or self.current[k] == v:
            return
        self.remember()
        self.current[k] = v
        self.sync_controls()
        self.refresh_list()
        self.paint_sub()

    def style_value(self, k, v):
        self.sliders[k][1].setText(str(v))
        if not self.syncing:
            self.change(k, v)

    def track(self, key, v):
        if not self.changing():
            self.sync_controls()
            return
        if (
            not v
            and key in ("original", "translated")
            and not self.current["translated" if key == "original" else "original"]
        ):
            self.notice("至少保留一條字幕軌")
            self.sync_controls()
            return
        self.change(key, not v if key == "muted" else v)

    def mute_toggle(self):
        if self.current:
            self.change("muted", not self.current["muted"])

    def sync_controls(self):
        c = self.current
        self.syncing = True
        try:
            for i, b in enumerate(self.modes):
                b.setChecked(i == (c["mode"] if c else self.preferred_mode))
            self.safety.setVisible(bool(c and c["mode"] == 1))
            for cb in self.tracks:
                cb.setEnabled(bool(c))
            self.props.setEnabled(bool(c))
            self.sync_audio()
            if not c:
                for cb in self.tracks:
                    cb.setChecked(False)
                return
            self.typeface.setCurrentIndex(FONTS.index(c["font"]))
            self.color.setCurrentIndex(COLORS.index(c["color"]))
            self.effect.setCurrentIndex(c["animation"])
            self.order.setCurrentIndex(int(c["reverse"]))
            for key, (s, v) in self.sliders.items():
                s.setValue(c[key])
                v.setText(str(c[key]))
            flags = c["original"], c["translated"], not c["muted"]
            for cb, flag in zip(self.tracks, flags):
                cb.setChecked(flag)
            self.mute.setText("\ue74f" if c["muted"] else "\ue767")
            self.timeline.set_tracks(*flags)
        finally:
            self.syncing = False
        self.refresh_info()

    def refresh(self, i=0):
        self.starts = [r["start"] for r in self.rows]
        self.max_ends = []
        for r in self.rows:
            self.max_ends.append(max(r["end"], self.max_ends[-1] if self.max_ends else 0))
        self.sync_controls()
        self.refresh_list()
        self.select(min(max(i, 0), len(self.rows) - 1))

    def refresh_list(self):
        self.bad = problems(self.current) if self.current else {}
        self.issues.setText(f"{len(self.bad)} 句待確認    F8" if self.bad else "未發現時間或空白問題")
        self.issues.setEnabled(bool(self.bad))
        with QSignalBlocker(self.listing):
            self.listing.clear()
            for i, r in enumerate(self.rows):
                title = f"{i + 1:02}   {clock(r['start'])}" + ("   !" if i in self.bad else "")
                if r.get("locked"):
                    title += "   鎖定"
                elif r.get("manual"):
                    title += "   手動"
                it = QListWidgetItem(title + "\n" + r["text"].replace("\n", " "), self.listing)
                it.setToolTip(self.bad.get(i, "") + "\n" + r["text"] + "\n" + r["tr"])
                if i in self.bad:
                    it.setForeground(QColor("#ffbd83"))
            self.filter_rows()
            self.listing.setCurrentRow(self.sel if self.row else -1)

    def find(self):
        self.library.setCurrentIndex(1)
        self.search.setFocus()
        self.search.selectAll()

    def filter_rows(self, *_):
        q = self.search.text().strip().casefold()
        with QSignalBlocker(self.listing):
            for i, r in enumerate(self.rows):
                item = self.listing.item(i)
                if item:
                    item.setHidden(q not in (r["text"] + "\n" + r["tr"]).casefold())

    def next_problem(self):
        if self.bad:
            self.library.setCurrentIndex(1)
            self.search.clear()
            self.pick(next((i for i in self.bad if i > self.sel), next(iter(self.bad))))
            self.notice(self.bad[self.sel])
        else:
            self.notice("沒有時間重疊、過短或空白的字幕")

    def select(self, i):
        self.flush()
        self.sel = i if 0 <= i < len(self.rows) else -1
        row = self.row
        self.syncing = True
        try:
            self.row_label.setText(f"第 {self.sel + 1:02} 句   /   {len(self.rows)}" if row else "尚無字幕")
            self.lock_btn.setEnabled(bool(row))
            self.lock_btn.setText("解鎖" if row and row.get("locked") else "鎖定")
            self.translation.setReadOnly(bool(row and row.get("locked")))
            self.translation.setToolTip(row.get("review", "") if row else "")
            self.row_time.setText(f"{(row['end'] - row['start']) / 1000:.2f} 秒" if row else "")
            for f, k in zip(self.fields, ("start", "end")):
                f.setText(clock(row[k]) if row else "")
                f.setEnabled(bool(row))
            for e, k in [(self.source, "text"), (self.translation, "tr")]:
                e.setEnabled(bool(row))
                value = row[k] if row else ""
                if e.toPlainText() != value:
                    with QSignalBlocker(e):
                        e.setPlainText(value)
            with QSignalBlocker(self.listing):
                self.listing.setCurrentRow(self.sel)
            self.timeline.set_rows(self.rows, self.sel)
        finally:
            self.syncing = False
        self.paint_sub()

    def pick(self, i):
        if not 0 <= i < len(self.rows):
            return
        self.player.pause()
        self.select(i)
        self.seek(self.rows[i]["start"])
        self.props.setCurrentIndex(0)

    def step(self, delta):
        if self.rows:
            self.pick(max(0, min(len(self.rows) - 1, self.sel + delta)))

    def commit_time(self):
        if self.syncing or not self.row or not any(f.isModified() for f in self.fields):
            return
        self.player.pause()
        for f in self.fields:
            f.setModified(False)
        try:
            a, b = [parse(f.text()) for f in self.fields]
            if (a, b) != (self.row["start"], self.row["end"]):
                self.trim(self.sel, a, b)
        except ValueError as e:
            self.notice(str(e))
            self.select(self.sel)

    def trim(self, i, a, b):
        if not self.changing() or not 0 <= i < len(self.rows):
            return
        total = self.player.duration()
        if (
            a < 0
            or a >= b
            or (i > 0 and a < self.rows[i - 1]["start"])
            or (i + 1 < len(self.rows) and a > self.rows[i + 1]["start"])
            or (total and b > total + 50)
        ):
            self.notice("請確認起訖順序，並讓時間落在影片範圍內")
            self.select(i)
            return
        self.remember()
        self.rows[i].update(start=a, end=b)
        self.refresh(i)
        self.seek(a)

    def insert(self):
        if not self.changing():
            return
        self.player.pause()
        a = self.player.position()
        i = bisect_right(self.starts, a)
        if i and self.rows[i - 1]["end"] > a:
            self.notice("這裡已有字幕，請使用分割或移到空白處新增")
            return
        b = min(a + 2500, self.player.duration() or a + 2500)
        if i < len(self.rows):
            b = min(b, self.rows[i]["start"])
        if b <= a:
            return self.notice("已到片尾，請往前移動播放頭")
        self.remember()
        self.rows.insert(i, {"start": a, "end": b, "text": "", "tr": ""})
        self.refresh(i)
        self.props.setCurrentIndex(0)
        self.source.setFocus()

    def divide(self):
        if not self.changing() or not self.row:
            return
        pos = self.player.position()
        if self.sel + 1 < len(self.rows) and pos >= self.rows[self.sel + 1]["start"]:
            return self.notice("與下一句重疊，請先調整時間再分割")
        try:
            pair = split(self.row, pos)
        except ValueError as e:
            return self.notice(str(e))
        self.remember()
        i = self.sel
        self.rows[i : i + 1] = pair
        self.refresh(i + 1)
        self.notice("已按播放頭分割，請檢查原文及譯文斷句")

    def join(self):
        if not self.changing() or not self.row:
            return
        i = self.sel
        if i + 1 >= len(self.rows):
            return self.notice("這是最後一句")
        self.remember()
        self.rows[i : i + 2] = [merge(self.rows[i], self.rows[i + 1])]
        self.refresh(i)

    def erase(self):
        if not self.changing() or not self.row:
            return
        self.remember()
        self.rows.pop(self.sel)
        self.refresh(self.sel)
        self.notice("已刪除字幕，可按 Ctrl+Z 復原")
