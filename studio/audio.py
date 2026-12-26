"""Local Demucs controls, synchronized preview and karaoke workflow."""

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QCheckBox, QFileDialog

from .actions import preferred_model
from .document import ROOT, srt
from .stems import ready, stem_folder, track_inputs
from .theme import add, button, combo, label, panel, rule, slider
from .translate import LOCAL


class AudioTools:
    def build_audio(self):
        self.stem_players = []
        self.pending_audio = None
        self.player.playbackStateChanged.connect(self.sync_playback)
        self.player.playbackRateChanged.connect(self.sync_playback)
        self.player.positionChanged.connect(self.sync_playback)
        self.sound_status = label("尚未分離", "quiet")
        self.sound_status.setStyleSheet("color:#79dac3")
        self.sound_buttons = {}
        choices = panel(False, 0, 3)
        for mode, name in [("original", "原音"), ("mix", "伴奏"), ("voice", "純人聲")]:
            b = button(name, lambda m=mode: self.select_sound(m), "border")
            b.setCheckable(True)
            b.setStyleSheet(
                "QPushButton:checked {background:#493865; border:1px solid #b79cf8; color:#faf6ff}"
            )
            self.sound_buttons[mode] = b
            add(choices, (b, 1))
        self.voice_slider = slider(0, 100, 0)
        self.voice_readout = label("0%", "time")
        self.voice_slider.valueChanged.connect(self.adjust_voice)
        self.voice_slider.sliderReleased.connect(self.commit_voice)
        self.wav_btn = button("另存目前音軌 WAV", self.save_wave, "border")
        self.karaoke_translate = QCheckBox("加上翻譯字幕")
        self.karaoke_engine = combo(["AI 語境翻譯 · Ollama", "英文 → 繁中 · MarianMT"])
        self.karaoke_engine.hide()
        self.karaoke_translate.toggled.connect(self.karaoke_engine.setVisible)
        self.karaoke_translate.setToolTip("本機翻譯，不連網。已有譯文時沿用原稿。")
        self.karaoke_note = label("", "quiet")
        self.karaoke_note.setWordWrap(True)
        note = label("選伴奏或純人聲會在本機分離音軌。調到 0% 可去除歌聲。", "quiet")
        note.setWordWrap(True)
        page = add(
            panel(True, 14, 10),
            add(panel(), label("人聲分離", "heading"), 1, self.sound_status),
            choices,
            add(panel(), label("伴奏中的人聲"), 1, self.voice_readout),
            self.voice_slider,
            note,
            self.wav_btn,
            rule(),
            label("卡拉 OK", "heading"),
            self.karaoke_note,
            self.karaoke_translate,
            self.karaoke_engine,
            button("一鍵製作卡拉 OK", self.karaoke, "primary"),
            1,
        )
        self.audio_tab = self.props.addTab(self.scroller(page), "AI 音訊")
        self.props.setStyleSheet("QTabBar::tab {padding:10px 7px; font-size:13px}")

    def show_audio(self):
        if self.changing():
            self.props.setCurrentIndex(self.audio_tab)

    def available_stems(self):
        if self.current:
            try:
                folder = stem_folder(self.home, self.current)
                if ready(folder):
                    return folder
            except OSError:
                pass
        return None

    def sync_audio(self):
        c = self.current
        folder = self.available_stems()
        mode = c["sound"] if c else "original"
        for key, b in self.sound_buttons.items():
            b.setChecked(key == mode)
        self.sound_status.setText("已分離" if folder else "尚未分離" if mode == "original" else "請重新分離")
        self.voice_slider.setEnabled(mode == "mix" and bool(folder))
        value = c["voice_level"] if c else 0
        self.voice_slider.setValue(value)
        self.voice_readout.setText(f"{value}%")
        title = {"original": "原音", "mix": f"伴奏＋{value}% 人聲" if value else "伴奏", "voice": "純人聲"}[
            mode
        ]
        self.sound_title = title
        self.tracks[2].setText("A1    " + title)
        self.wav_btn.setEnabled(bool(c and not c["muted"]))
        translated = any(r["tr"].strip() for r in self.rows)
        self.karaoke_translate.setEnabled(not translated)
        if translated:
            self.karaoke_translate.setChecked(False)
        self.karaoke_note.setText(
            ("沿用現有字幕" if self.rows else "從純人聲自動辨識歌詞")
            + "，搭配純伴奏與逐句掃色，直接匯出 MP4。"
        )
        use_stems = folder and mode != "original"
        if use_stems:
            inputs, mapping = track_inputs(c, folder)
            self.timeline.set_mix(
                "人聲" if mode == "voice" else "混音" if value else "伴奏", inputs + mapping
            )
        else:
            self.timeline.set_mix(
                "原音" if mode == "original" else "缺軌", [] if mode == "original" else ["-an"]
            )
        self.audio.setMuted(bool(not c or c["muted"] or mode != "original"))
        self.preview_tracks(folder if use_stems else None)

    def preview_tracks(self, folder):
        if folder != getattr(self, "preview_folder", None):
            self.stop_tracks()
            self.preview_folder = folder
            if folder:
                for file in ("music.flac", "vocals.flac"):
                    player = QMediaPlayer(self)
                    output = QAudioOutput(self)
                    player.setAudioOutput(output)
                    output.setMuted(True)
                    self.stem_players.append((player, output))
                    player.errorOccurred.connect(lambda *_: self.notice("無法預聽分離音軌，請重新分離。"))
                    player.setSource(QUrl.fromLocalFile(str(folder / file)))
        if folder:
            self.set_levels(self.current["voice_level"])
            self.sync_playback()

    def set_levels(self, amount):
        if not self.stem_players:
            return
        voice = self.current["sound"] == "voice"
        for (_, output), level in zip(self.stem_players, (0, 1) if voice else (1, amount / 100)):
            output.setVolume(level)
            output.setMuted(self.current["muted"] or not level)

    def stop_tracks(self):
        self.preview_folder = None
        for player, output in self.stem_players:
            player.stop()
            player.setSource(QUrl())
            player.setAudioOutput(None)
            player.deleteLater()
            output.deleteLater()
        self.stem_players.clear()

    def sync_playback(self, *_):
        for player, _output in self.stem_players:
            if abs(player.playbackRate() - self.player.playbackRate()) > 0.001:
                player.setPlaybackRate(self.player.playbackRate())
            if not self.player.isPlaying():
                if player.isPlaying():
                    player.pause()
                continue
            ms = self.player.position()
            if player.duration() and ms >= player.duration():
                player.pause()
                continue
            if not player.isPlaying() or abs(player.position() - ms) > 140:
                player.setPosition(ms)
            if not player.isPlaying():
                player.play()

    def adjust_voice(self, value):
        self.voice_readout.setText(f"{value}%")
        if not self.syncing:
            self.set_levels(value)
            if not self.voice_slider.isSliderDown():
                self.commit_voice()

    def commit_voice(self):
        self.change("voice_level", self.voice_slider.value())

    def select_sound(self, mode):
        if not self.changing():
            return
        if mode != "original" and not self.available_stems():
            self.sync_controls()
            return self.start_separation(mode)
        self.apply_sound(mode)

    def apply_sound(self, mode):
        changes = {"sound": mode, "muted": False}
        if mode == "mix":
            changes["voice_level"] = 0
        if any(self.current[k] != v for k, v in changes.items()):
            self.remember()
            self.current.update(changes)
            self.changed()
        self.sync_controls()
        self.notice("已切換至" + self.sound_title + " · 按 F5 預聽")

    def start_separation(self, mode):
        self.player.pause()
        self.flush()
        self.pending_audio = mode
        try:
            self.jobs.separate(self.current, self.home, self.player.duration())
        except (OSError, ValueError, RuntimeError) as e:
            self.pending_audio = None
            self.error(e)

    def audio_path(self, suffix, ext):
        title = "匯出卡拉 OK" if ext == "mp4" else "匯出音軌"
        name = Path(self.current["path"]).stem + "_" + suffix + "." + ext
        file, _ = QFileDialog.getSaveFileName(
            self, title, str(ROOT / "output" / name), f"{ext.upper()} (*.{ext})"
        )
        if not file:
            return None
        path = Path(file)
        if not path.suffix:
            path = path.with_suffix("." + ext)
            if path.exists() and not self.ask("檔名重複", "取代現有檔案？"):
                return None
        if path.suffix.lower() != "." + ext or any(
            path.resolve() == Path(c["path"]).resolve() for c in self.clips
        ):
            self.error("請使用正確的副檔名及不同於原片的檔名。")
            return None
        return path

    def save_wave(self):
        if not self.changing():
            return
        self.player.pause()
        path = self.audio_path(self.sound_title, "wav")
        if path:
            try:
                self.jobs.burn(
                    self.current, path, self.monitor.aspect(), self.player.duration(), audio_only=True
                )
            except (ValueError, OSError, RuntimeError) as exc:
                self.error(exc)

    def karaoke(self):
        if not self.changing():
            return
        self.player.pause()
        self.commit_time()
        self.flush()
        path = self.audio_path("卡拉OK", "mp4")
        if not path:
            return
        self.karaoke_target = path
        self.karaoke_before = self.jobs.signature(path)
        self.karaoke_local = self.karaoke_translate.isChecked() and not any(
            r["tr"].strip() for r in self.rows
        )
        self.karaoke_ai = self.karaoke_local and self.karaoke_engine.currentIndex() == 0
        if not self.available_stems():
            return self.start_separation("karaoke")
        self.next_karaoke()

    def next_karaoke(self):
        c = self.current
        try:
            if not self.rows:
                self.pending_audio = "karaoke"
                source = dict(c, path=str(self.available_stems() / "vocals.flac"))
                self.jobs.transcribe(
                    source,
                    self.player.duration(),
                    preferred_model(),
                    "en" if self.karaoke_local and not self.karaoke_ai else "",
                    audio_mode="music",
                )
                return
            if self.karaoke_local:
                self.karaoke_local = False
                self.pending_audio = "karaoke"
                if self.karaoke_ai:
                    return self.run_ai()
                self.jobs.translate(c, LOCAL)
                return
            if self.jobs.signature(self.karaoke_target) != self.karaoke_before:
                raise ValueError("目的檔案已變更，請選擇新檔名。")
            changes = {
                "sound": "mix",
                "voice_level": 0,
                "muted": False,
                "animation": 2,
                "original": True,
                "translated": any(r["tr"].strip() for r in self.rows),
            }
            srt(dict(c, **changes))
            self.remember()
            c.update(changes)
            self.refresh(self.sel)
            self.autosave()
            self.jobs.burn(c, self.karaoke_target, self.monitor.aspect(), self.player.duration())
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            self.pending_audio = None
            self.error(exc)
