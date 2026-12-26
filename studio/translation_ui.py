"""Native review workspace. Drafts stay outside the clip until explicitly applied."""

import json
from copy import deepcopy

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHeaderView,
    QInputDialog,
    QPlainTextEdit,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .document import clock, write
from .jobs import Jobs
from .llm import DEFAULTS, KINDS, LANGS, STYLES, eligible, local_models
from .theme import add, button, combo, label, panel, rule

AI = "ollama"
PREF = "翻譯偏好.json"


def settings(home):
    defaults = DEFAULTS.copy()
    try:
        saved = json.loads((home / PREF).read_text("utf8"))
        for k, v in defaults.items():
            if type(saved.get(k)) == type(v):
                defaults[k] = saved[k]
        for key, allowed in (("language", LANGS), ("genre", KINDS), ("style", STYLES)):
            if defaults[key] not in allowed:
                defaults[key] = DEFAULTS[key]
    except (OSError, ValueError, AttributeError):
        pass
    return defaults


def payload(rows, cfg, mode="all", indices=None):
    ids = eligible(rows, cfg["manual"]) if indices is None else indices
    return {
        "mode": mode,
        "indices": ids,
        "settings": cfg,
        "rows": [{k: r[k] for k in ("start", "end", "text", "tr")} for r in rows],
    }


def apply_draft(rows, translations, flags, manual=True):
    for i in eligible(rows, manual):
        key = str(i + 1)
        if key in translations:
            rows[i]["tr"] = translations[key]
            rows[i].pop("manual", None)
            rows[i].pop("review", None)
            if flags.get(key):
                rows[i]["review"] = flags[key]


class TranslationStudio(QDialog):
    def __init__(self, win, *, autodetect=True):
        super().__init__(win)
        self.win = win
        self.home = win.home
        self.cfg = settings(self.home)
        self.rows = deepcopy(win.rows)
        self.draft = {}
        self.edited = set()
        self.brief_key = None
        self.brief = ""
        self.flags = {}
        self.options = []
        self.jobs = Jobs(self)
        self.jobs.progress.connect(self.progress)
        self.jobs.done.connect(self.done_job)
        self.setWindowTitle("拾幕 Studio  ·  AI 翻譯工作室")
        self.resize(
            min(1120, self.screen().availableGeometry().width() - 50),
            min(748, self.screen().availableGeometry().height() - 78),
        )
        self.setStyleSheet("""
        QDialog {background:#121218}
        QWidget#rail, QWidget#rail QWidget#panel {background:#1c1c25}
        QLabel#studioTitle {font-size:21px;font-weight:bold;color:#f6f5ff}
        QLabel#chip {color:#80dfc1;background:#183630;border-radius:5px;padding:5px 9px}
        QLabel#section {font-size:14px;color:#cbb3ff;font-weight:bold}
        QTableWidget {background:#191921;alternate-background-color:#1e1e27;border:1px solid #32323d;
        border-radius:6px;gridline-color:#333341;outline:0;font-size:14px}
        QTableWidget::item {padding:5px;border-bottom:1px solid #30303c}
        QTableWidget::item:selected {background:#403554;color:#fff}
        QHeaderView::section {background:#282832;color:#c6c5d5;border:0;text-align:left;padding:7px}
        QCheckBox:hover, QPushButton#link:hover {color:#f5ecff}
        QPushButton:disabled {color:#797987}
        QPushButton#primary:disabled {background:#33333e;color:#8d8b9c}
        QPlainTextEdit {font-size:14px}
        """)
        main = QVBoxLayout(self)
        main.setContentsMargins(16, 12, 16, 14)
        main.setSpacing(10)
        self.connection = label("偵測中", "chip")
        main.addWidget(
            add(
                panel(False, 4, 9),
                label("AI 翻譯工作室", "studioTitle"),
                1,
                self.connection,
                button("重新偵測", self.detect, "link"),
            )
        )
        self.model = combo([])
        self.style_box = combo(list(STYLES))
        self.genre = combo(KINDS)
        self.language = combo(LANGS)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("補充故事背景、人名或慣用譯法…")
        self.notes.setPlainText(win.current.get("ai_notes", ""))
        self.notes.setFixedHeight(76)
        self.side = panel(True, 13, 7, "rail")
        self.side.setFixedWidth(245)
        add(self.side, label("翻譯設定", "section"))
        for text, field, key in [
            ("本機模型", self.model, "model"),
            ("目標語言", self.language, "language"),
            ("內容類型", self.genre, "genre"),
            ("翻譯風格", self.style_box, "style"),
        ]:
            field.setCurrentText(self.cfg[key])
            add(self.side, label(text, "quiet"), field)
        add(self.side, label("背景與詞彙", "quiet"), self.notes, rule())
        self.checks = {}
        for k, name in [
            ("context", "分析全片上下文"),
            ("idioms", "辨識俚語與隱喻"),
            ("tone", "保留原文情緒和語氣"),
            ("proof", "第二輪 AI 校稿"),
            ("manual", "保留手動譯文"),
        ]:
            check = QCheckBox(name)
            check.setChecked(self.cfg[k])
            self.checks[k] = check
            add(self.side, check)
        add(self.side, button("儲存設定", self.save_prefs, "border", "套用至辨識與卡拉 OK 的 AI 翻譯"), 1)
        self.checks["manual"].toggled.connect(self.update_counts)
        self.info = label("", "quiet")
        self.preview = button(
            "試譯五句", lambda: self.run("preview"), "border", "從選取句開始，跳過受保護的譯文"
        )
        self.whole = button("AI 翻譯全片", lambda: self.run("all"), "primary", "先產生草稿，確認後才寫入專案")
        self.check_btn = button(
            "AI 校稿", lambda: self.run("check"), "border", "校對已有譯文，檢查漏譯、誤聽及用詞"
        )
        self.toolbar = add(panel(False, 0, 6), self.info, 1, self.check_btn, self.preview, self.whole)
        self.table = QTableWidget(len(self.rows), 4)
        self.table.setHorizontalHeaderLabels(["時間", "原文", "目前譯文", "AI 草稿"])
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setColumnWidth(0, 85)
        for i in range(1, 4):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Stretch)
        for i in range(len(self.rows)):
            self.paint_row(i)
        self.table.currentCellChanged.connect(self.show_row)
        self.table.cellDoubleClicked.connect(self.edit_draft)
        self.summary = label("選一句試譯，或先校對現有字幕。鎖定的譯文不會被取代。", "quiet")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.summary.setMaximumHeight(66)
        self.review = label("", "quiet")
        self.review.setWordWrap(True)
        self.review.setStyleSheet("color:#ffd194")
        self.lock = button("鎖定譯文", self.toggle_lock, "link")
        self.single = panel(False, 0, 3)
        for k, name in [
            ("one", "重譯本句"),
            ("variants", "三種譯法"),
            ("explain", "解釋"),
            ("emotion", "更有感情"),
            ("short", "縮短"),
        ]:
            add(self.single, button(name, lambda m=k: self.run(m), "border"))
        add(self.single, 1, self.lock)
        self.options_panel = panel(True, 0, 3)
        self.options_panel.hide()
        self.right = add(
            panel(True, 5, 9),
            self.toolbar,
            self.summary,
            (self.table, 1),
            self.review,
            self.single,
            self.options_panel,
        )
        scroll = win.scroller(self.side)
        scroll.setFixedWidth(264)
        main.addWidget(add(panel(False, 0, 11), scroll, (self.right, 1)), 1)
        self.note = label("全程使用本機 Ollama。按兩下草稿可編輯，清空可略過該句。", "quiet")
        self.note.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setFixedSize(120, 9)
        self.bar.setTextVisible(False)
        self.cancel = button("取消工作", self.jobs.cancel, "border")
        self.cancel.hide()
        self.bar.hide()
        self.apply_btn = button("套用草稿", self.apply, "primary")
        self.leave = button("關閉", self.reject, "border")
        main.addWidget(
            add(panel(False, 3, 8), (self.note, 1), self.bar, self.cancel, self.leave, self.apply_btn)
        )
        self.table.setCurrentCell(max(0, win.sel), 1)
        self.update_counts()
        self.net = QNetworkAccessManager(self)
        self.net.setProxy(QNetworkProxy(QNetworkProxy.NoProxy))
        self.request = None
        if autodetect:
            self.detect()

    def detect(self):
        if self.request or self.jobs.proc:
            return
        self.connection.setText("偵測中…")
        request = QNetworkRequest(QUrl("http://127.0.0.1:11434/api/tags"))
        request.setTransferTimeout(3500)
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        self.request = self.net.get(request)
        self.request.finished.connect(self.detected)

    def detected(self):
        reply, self.request = self.request, None
        try:
            names = local_models(json.loads(bytes(reply.readAll())))
        except (ValueError, TypeError, AttributeError):
            names = []
        reply.deleteLater()
        selected = self.model.currentText() or self.cfg["model"]
        self.model.clear()
        self.model.addItems(names)
        self.model.setCurrentText(selected)
        self.connection.setText(f"Ollama   ·   {len(names)} 個本機模型" if names else "找不到本機模型")
        if not names:
            self.note.setText("請啟動 Ollama 並確認已安裝模型，再按「重新偵測」。")

    def paint_row(self, i):
        row = self.rows[i]
        key = str(i + 1)
        state = "鎖定" if row.get("locked") else "手動" if row.get("manual") else str(i + 1).zfill(2)
        stamp = clock(row["start"])[:-4]
        for col, text in enumerate([state + "\n" + stamp, row["text"], row["tr"], self.draft.get(key, "")]):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            if col in (0, 3):
                item.setForeground(
                    QColor("#ffd187" if self.flags.get(key) else "#afa1cf" if not col else "#87e8cd")
                )
            self.table.setItem(i, col, item)
        self.table.setRowHeight(i, 68)

    def update_counts(self):
        manual = self.checks["manual"].isChecked()
        indexes = eligible(self.rows, manual)
        self.info.setText(f"{len(indexes)} / {len(self.rows)} 句可翻譯")
        count = sum(str(i + 1) in self.draft for i in indexes)
        self.apply_btn.setText(f"套用 {count} 句" if count else "套用草稿")
        self.apply_btn.setEnabled(bool(count) and not self.jobs.proc)

    def show_row(self, *_):
        self.options_panel.hide()
        i = self.table.currentRow()
        if i >= 0:
            self.lock.setText("解除鎖定" if self.rows[i].get("locked") else "鎖定譯文")
            self.review.setText(self.flags.get(str(i + 1), self.rows[i].get("review", "")))
            self.review.setVisible(bool(self.review.text()))
        else:
            self.review.hide()

    def toggle_lock(self):
        i = self.table.currentRow()
        if i >= 0:
            self.win.set_lock(i)
            self.rows[i]["locked"] = self.win.rows[i].get("locked", False)
            self.paint_row(i)
            self.show_row()
            self.update_counts()

    def edit_draft(self, i, column):
        if column != 3 or self.jobs.proc:
            return
        if i not in eligible(self.rows, self.checks["manual"].isChecked()):
            self.note.setText("這句受保護，請先解除鎖定或取消保留手動譯文。")
            return
        key = str(i + 1)
        text, ok = QInputDialog.getMultiLineText(
            self, "編輯第 " + key + " 句草稿", self.rows[i]["text"], self.draft.get(key, self.rows[i]["tr"])
        )
        if not ok:
            return
        if text.strip():
            self.stage(i, text.strip(), "")
            self.edited.add(i)
        else:
            self.edited.discard(i)
            self.draft.pop(key, None)
            self.flags.pop(key, None)
            self.paint_row(i)
        self.show_row()
        self.update_counts()

    def save_prefs(self):
        if not self.model.currentText():
            self.note.setText("請先開啟 Ollama 並重新偵測模型。")
            return False
        if len(self.notes.toPlainText()) > 700:
            self.note.setText("背景與詞彙請控制在 700 字內。")
            return False
        self.cfg = dict(
            model=self.model.currentText(),
            language=self.language.currentText(),
            style=self.style_box.currentText(),
            genre=self.genre.currentText(),
            **{k: w.isChecked() for k, w in self.checks.items()},
        )
        try:
            write(self.home / PREF, json.dumps(self.cfg, ensure_ascii=False))
        except OSError as e:
            self.note.setText(str(e))
            return False
        notes = self.notes.toPlainText().strip()
        if notes != self.win.current.get("ai_notes", ""):
            self.win.remember()
            self.win.current["ai_notes"] = notes
            self.win.changed()
        self.note.setText("偏好已儲存。背景與詞彙會隨這支影片的專案保存。")
        return True

    def run(self, mode):
        if self.jobs.proc or not self.save_prefs():
            return
        i = self.table.currentRow()
        ids = eligible(self.rows, self.cfg["manual"])
        if self.cfg["manual"] and mode != "explain":
            ids = [j for j in ids if j not in self.edited]
        if mode == "preview":
            ids = [j for j in ids if j >= i][:5]
        elif mode == "check":
            ids = [j for j in ids if self.draft.get(str(j + 1), self.rows[j]["tr"]).strip()]
        elif mode != "all":
            ids = [i] if i >= 0 and (i in ids or mode == "explain") else []
        if not ids:
            self.note.setText("沒有可處理的句子。請確認已選取原文、是否鎖定或保留手動譯文。校稿需先有譯文。")
            return
        self.mode = mode
        self.start_row = i
        cfg = dict(self.cfg, notes=self.win.current.get("ai_notes", ""))
        self.run_key = tuple(
            cfg[k] for k in ("model", "genre", "language", "style", "notes", "context", "tone", "idioms")
        )
        if self.brief_key == self.run_key and self.brief:
            cfg["summary"] = self.brief
        content = self.rows
        if mode not in ("all", "preview"):
            content = [dict(r, tr=self.draft.get(str(j + 1), r["tr"])) for j, r in enumerate(self.rows)]
        self.options_panel.hide()
        self.busy(True)
        try:
            self.jobs.llm(payload(content, cfg, mode, ids), self.home)
        except (OSError, ValueError, RuntimeError) as e:
            self.done_job("error", str(e))

    def busy(self, active):
        for w in [self.side, self.right, self.leave, self.apply_btn]:
            w.setEnabled(not active)
        self.bar.setVisible(active)
        self.cancel.setVisible(active)

    def progress(self, msg, percent):
        self.note.setText(msg)
        self.bar.setRange(0, 100 if percent >= 0 else 0)
        self.bar.setValue(max(0, percent))

    def done_job(self, kind, res):
        self.busy(False)
        if kind != "llm":
            self.note.setText(str(res))
            self.update_counts()
            return
        if res["summary"]:
            self.brief_key, self.brief = self.run_key, res["summary"]
            self.summary.setText(res["summary"])
            self.summary.setToolTip(res["summary"])
        else:
            self.summary.setText("已關閉全片分析，保留本次的風格與詞彙設定。")
            self.summary.setToolTip("")
        for key, text in res["translations"].items():
            self.stage(int(key) - 1, text, res["flags"].get(key, ""))
        self.show_row()
        self.update_counts()
        if res["options"]:
            for w in self.options:
                self.options_panel.layout().removeWidget(w)
                w.deleteLater()
            self.options = []
            for name, value in res["options"].items():
                if self.mode == "explain":
                    w = label(name + "  ·  " + value, "quiet")
                    w.setWordWrap(True)
                    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
                else:
                    w = button(name + "    " + value, lambda t=value: self.choose(t), "border", value)
                add(self.options_panel, w)
                self.options.append(w)
            self.options_panel.show()
        self.note.setText(
            "按一個譯法加入草稿。"
            if self.mode == "variants"
            else "已分析原文，請對照音訊確認。"
            if self.mode == "explain"
            else f"完成 {len(res['translations'])} 句，{len(res['flags'])} 句有校對意見。套用前不會改寫譯文。"
        )

    def choose(self, text):
        self.stage(self.start_row, text, "")
        self.edited.add(self.start_row)
        self.options_panel.hide()
        self.update_counts()

    def stage(self, i, text, warning):
        key = str(i + 1)
        self.edited.discard(i)
        self.draft[key] = text
        self.flags[key] = warning
        self.paint_row(i)

    def apply(self):
        self.win.remember()
        apply_draft(self.win.rows, self.draft, self.flags, self.checks["manual"].isChecked())
        for i in self.edited:
            if not self.win.rows[i].get("locked"):
                self.win.rows[i]["manual"] = True
        self.win.current["translated"] = True
        self.win.refresh(self.table.currentRow())
        self.win.pick(self.table.currentRow())
        self.win.library.setCurrentIndex(1)
        self.win.autosave()
        self.win.notice("已套用 AI 譯文，可用 Ctrl+Z 復原或按 F8 查看待確認句子。")
        self.accept()

    def reject(self):
        if self.jobs.proc:
            self.jobs.cancel()
            return
        if self.draft and not self.win.ask("尚未套用", "捨棄這次尚未套用的 AI 草稿？"):
            return
        super().reject()
