import os
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QMessageBox,
    QVBoxLayout,
)

from .document import ROOT, ass, clock, problems, srt, write
from .theme import combo, label
from .translate import LOCAL
from .translation_ui import AI, TranslationStudio, apply_draft, payload, settings

LOCAL_LABEL = "本機英翻繁中（離線）"
TARGETS = {
    "繁體中文": "zh-TW",
    "英文": "en",
    "簡體中文": "zh-CN",
    "日文": "ja",
    "韓文": "ko",
    "法文": "fr",
    "泰文": "th",
}


def preferred_model():
    # Only select small if it is already available without a network request.
    try:
        from huggingface_hub import try_to_load_from_cache

        cache = os.environ.get("WHISPER_MODEL_DIR", "").strip() or None
        if all(
            isinstance(try_to_load_from_cache("Systran/faster-whisper-small", file, cache_dir=cache), str)
            for file in ("model.bin", "config.json", "tokenizer.json")
        ):
            return "small"
    except (ImportError, OSError, ValueError):
        pass
    return "base"


class Tasks:
    _after_asr = None

    def ai_studio(self):
        if not self.changing():
            return
        self.player.pause()
        self.commit_time()
        self.flush()
        dialog = TranslationStudio(self)
        dialog.exec()
        dialog.deleteLater()

    def run_ai(self):
        cfg = settings(self.home)
        cfg["notes"] = self.current.get("ai_notes", "")
        spec = payload(self.rows, cfg)
        if not spec["indices"]:
            raise ValueError("沒有可翻譯的字幕，請先檢查鎖定或手動保留設定。")
        self.ai_manual = cfg["manual"]
        self.jobs.llm(spec, self.home)

    def ask(self, title, text):
        return (
            QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            == QMessageBox.Yes
        )

    def error(self, exc):
        self.notice("未能完成，請檢查設定")
        QMessageBox.warning(self, "拾幕 Studio", str(exc))

    def recognize(self):
        if not self.changing():
            return
        self.player.pause()
        dialog = QDialog(self)
        dialog.setWindowTitle("語音辨識")
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        models = combo(["tiny", "base", "small", "medium", "large-v2", "large-v3"])
        models.setCurrentText(preferred_model())
        lang = combo(["自動偵測", "中文", "英文", "日文", "韓文", "粵語"])
        audio = combo(["自動（語音過少時改用全片）", "歌曲／MV（保留歌聲）", "對話（略過靜音）"])
        device = combo(["自動（優先使用 NVIDIA GPU）", "CPU"])
        form.addRow("音訊類型", audio)
        form.addRow("Whisper 模型", models)
        form.addRow("原音語言", lang)
        form.addRow("運算裝置", device)
        layout.addLayout(form)
        offline = QCheckBox("僅使用本機模型")
        offline.setChecked(True)
        layout.addWidget(offline)
        layout.addWidget(label("取消勾選可連網下載所選模型。語音在本機辨識。", "quiet"))
        use_voice = QCheckBox("使用已分離的純人聲辨識歌詞")
        stems = self.available_stems()
        if stems:
            use_voice.setChecked(self.current["sound"] != "original")
            layout.addWidget(use_voice)
        local = QCheckBox("辨識後用本機英翻繁中（離線）")
        cfg = settings(self.home)
        llm = QCheckBox("辨識後用 AI 語境翻譯（本機 Ollama）")
        layout.addWidget(llm)
        layout.addWidget(label(f"{cfg['model']}  ·  {cfg['style']}  ·  {cfg['language']}", "quiet"))
        layout.addWidget(local)
        translate = QCheckBox("辨識後將全片原文字幕送至 Google 線上翻譯")
        target = combo(list(TARGETS))
        target.setEnabled(False)
        translate.toggled.connect(target.setEnabled)
        layout.addWidget(translate)
        translation = QFormLayout()
        translation.addRow("Google 譯文語言", target)
        layout.addLayout(translation)
        layout.addWidget(label("只有 Google 翻譯會傳送字幕文字。影片和聲音留在本機。", "quiet"))
        if self.rows:
            layout.addWidget(label("完成後將替換這支影片的原文與譯文，可復原。", "quiet"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("開始辨識")

        previous_language = lang.currentIndex()

        def use_local(enabled):
            nonlocal previous_language
            if enabled:
                previous_language = lang.currentIndex()
                translate.setChecked(False)
                lang.setCurrentText("英文")
            else:
                lang.setCurrentIndex(previous_language)
            lang.setEnabled(not enabled)

        def update_translation():
            buttons.button(QDialogButtonBox.Ok).setText(
                "辨識並翻譯全片"
                if translate.isChecked() or local.isChecked() or llm.isChecked()
                else "開始辨識"
            )

        local.toggled.connect(use_local)
        translate.toggled.connect(lambda on: local.setChecked(False) if on else None)
        local.toggled.connect(update_translation)
        translate.toggled.connect(update_translation)
        for box in (local, translate):
            box.toggled.connect(lambda on: llm.setChecked(False) if on else None)

        def use_ai(on):
            if on:
                local.setChecked(False)
                translate.setChecked(False)
            update_translation()

        llm.toggled.connect(use_ai)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if not dialog.exec():
            return
        if any(r.get("locked") or r.get("manual") for r in self.rows) and not self.ask(
            "重新辨識將重建字幕", "這會移除手動與鎖定的字幕。只要翻譯時請選「AI 翻譯」。仍要重新辨識嗎？"
        ):
            return
        self._after_asr = TARGETS[target.currentText()] if translate.isChecked() else None
        if llm.isChecked():
            self._after_asr = AI
        if local.isChecked():
            self._after_asr = LOCAL
        try:
            self.jobs.transcribe(
                dict(self.current, path=str(stems / "vocals.flac"))
                if use_voice.isChecked()
                else self.current,
                self.player.duration(),
                models.currentText(),
                ["", "zh", "en", "ja", "ko", "yue"][lang.currentIndex()],
                device.currentIndex() == 0,
                offline.isChecked(),
                audio_mode="music"
                if use_voice.isChecked()
                else ["auto", "music", "speech"][audio.currentIndex()],
            )
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            self._after_asr = None
            self.error(e)

    def translate(self):
        if not self.changing() or not self.rows:
            return self.notice("請先建立字幕")
        self.player.pause()
        choices = {
            "AI 語境翻譯（Ollama）": AI,
            LOCAL_LABEL: LOCAL,
            **{f"Google · {k}": v for k, v in TARGETS.items()},
        }
        t, ok = QInputDialog.getItem(self, "翻譯全片字幕", "翻譯方式與語言", list(choices), 0, False)
        if not ok:
            return
        if choices[t] == AI:
            return self.ai_studio()
        if not any(r["text"].strip() and not r.get("locked") and not r.get("manual") for r in self.rows):
            return self.notice("譯文皆已鎖定或手動修改。可在 AI 翻譯工作室調整保留設定。")
        if choices[t] == LOCAL:
            if any(r["tr"].strip() for r in self.rows) and not self.ask(
                "本機英翻繁中", "完成後會替換未鎖定的機器譯文，保留手動譯文。繼續嗎？"
            ):
                return
            return self.start_translation(LOCAL)
        if not self.ask(
            "使用 Google 線上翻譯",
            "將可翻譯的原文字幕送至 Google。保留已鎖定與手動譯文，影片和聲音留在本機。繼續嗎？",
        ):
            return
        self.start_translation(choices[t])

    def start_translation(self, target):
        try:
            if target == AI:
                return self.run_ai()
            self.jobs.translate(self.current, target)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            self.error(e)

    def export(self):
        if not self.changing():
            return
        self.commit_time()
        self.player.pause()
        self.flush()
        c = self.current
        if not self.rows and c["sound"] == "original":
            return self.notice("請先匯入或辨識字幕")
        try:
            if problems(c) and not self.ask(
                "有字幕待確認", f"有 {len(problems(c))} 句含重疊、過短或缺字。空白內容會略過。仍要匯出嗎？"
            ):
                return self.next_problem()
            subtitle = srt(c) if self.rows else ""
            fmt = {"MP4 影片 (*.mp4)": ".mp4", "SRT 字幕 (*.srt)": ".srt", "ASS 樣式字幕 (*.ass)": ".ass"}
            if not self.rows:
                fmt = {"MP4 影片 (*.mp4)": ".mp4"}
            name = (
                Path(c["path"]).stem
                + ("_short" if c["mode"] == 1 else "")
                + (
                    ("_dual" if c["translated"] and c["original"] else "_tr" if c["translated"] else "_sub")
                    if self.rows
                    else ""
                )
                + {"original": "", "voice": "_純人聲", "mix": "_伴奏" if not c["voice_level"] else "_混音"}[
                    c["sound"]
                ]
            )
            file, filt = QFileDialog.getSaveFileName(
                self, "匯出成品 · 依目前勾選的軌道", str(ROOT / "output" / name), ";;".join(fmt)
            )
            if not file:
                return
            path = Path(file)
            if not path.suffix:
                path = Path(file + fmt[filt])
                if path.exists() and not self.ask("檔名重複", "取代現有的檔案？"):
                    return
            ext = path.suffix.lower()
            if ext != fmt[filt]:
                raise ValueError("請讓副檔名與所選格式一致")
            if any(path.resolve() == Path(d["path"]).resolve() for d in self.clips):
                raise ValueError("請使用不同檔名，避免覆蓋專案素材")
            if ext == ".mp4":
                if not self.player.duration():
                    raise ValueError("影片尚未載入")
                self.jobs.burn(c, path, self.monitor.aspect(), self.player.duration())
            else:
                write(
                    path,
                    subtitle
                    if ext == ".srt"
                    else ass(c, 9 / 16 if c["mode"] == 1 else self.monitor.aspect()),
                )
                self.notice("已匯出 " + str(path))
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            self.error(e)

    def set_busy(self, busy):
        for w in [self.head, self.library, self.props, self.menuBar(), self.timeline, self.mute]:
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.cancel.setVisible(busy)

    def update_progress(self, message, value):
        if not self.cancel.isVisibleTo(self):
            self.set_busy(True)
        self.progress.setRange(0, 0 if value < 0 else 100)
        if value >= 0:
            self.progress.setValue(value)
        self.notice(message + (f"  {value}%" if value >= 0 else "…"))

    def finished(self, kind, result):
        audio_task, self.pending_audio = self.pending_audio, None
        target, self._after_asr = self._after_asr, None
        self.set_busy(False)
        if kind == "error":
            return self.error(result)
        if kind == "cancel":
            return self.notice(result)
        if kind == "separate":
            if audio_task == "karaoke":
                self.sync_controls()
                return self.next_karaoke()
            return self.apply_sound(audio_task or "mix")
        if kind == "wav":
            return self.notice("已匯出音軌  " + str(result))
        if kind == "burn":
            return self.notice("已匯出影片  " + str(result))
        if kind == "whisper":
            duration = self.player.duration()
            last = max(r["end"] for r in result)
            if (
                duration >= 30000
                and last < duration * 0.5
                and not self.ask(
                    "字幕只到影片前半段",
                    f"全片 {clock(duration)}，只辨識到 {clock(last)}，共 {len(result)} 句。\n"
                    "若後段還有歌聲，請選「否」保留原稿，再用「歌曲／MV」辨識。\n"
                    + ("仍要採用並翻譯嗎？" if target else "仍要採用這些字幕嗎？"),
                )
            ):
                return self.notice("已保留原稿")
        self.remember()
        if kind == "whisper":
            self.current.update(rows=result, original=True, translated=self.current["mode"] == 2)
        if kind == "translate":
            for r, t in zip(self.rows, result):
                if not r.get("manual") and not r.get("locked") and r["text"].strip():
                    r["tr"] = t
                    r.pop("review", None)
            self.current["translated"] = True
        if kind == "llm":
            apply_draft(self.rows, result["translations"], result["flags"], self.ai_manual)
            self.current["translated"] = True
        self.refresh(0)
        self.library.setCurrentIndex(1)
        self.pick(0)
        self.autosave()
        if audio_task == "karaoke":
            return self.next_karaoke()
        if kind == "whisper" and target:
            return self.start_translation(target)
        self.notice(
            ("辨識完成" if kind == "whisper" else "翻譯完成") + f" · 共 {len(self.rows)} 句，請校稿後匯出"
        )
