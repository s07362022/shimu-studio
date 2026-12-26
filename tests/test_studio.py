import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
)

from studio.document import FFMPEG, clip
from studio.jobs import Jobs
from studio.window import Studio

app = QApplication.instance() or QApplication([])


def wait(check):
    for _ in range(350):
        if check():
            return
        QTest.qWait(35)
    raise AssertionError("timed out")


class Integration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.video = self.folder / "測試.mp4"
        subprocess.run(
            [
                FFMPEG,
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=640x360:rate=25",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=400",
                "-t",
                "2",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(self.video),
            ],
            check=True,
        )
        self.c = clip(self.video)
        self.c["rows"] = [{"start": 0, "end": 1000, "text": "天星小輪", "tr": "Star Ferry"}]

    def test_recognize_then_translate_all_with_explicit_consent(self):
        win = Studio(home=self.folder)

        def approve(dialog):
            boxes = dialog.findChildren(QCheckBox)
            consent = next(b for b in boxes if "Google" in b.text())
            self.assertFalse(consent.isChecked())
            consent.setChecked(True)
            audio = next(b for b in dialog.findChildren(QComboBox) if "歌曲" in b.itemText(1))
            audio.setCurrentIndex(1)
            self.assertEqual(
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).text(), "辨識並翻譯全片"
            )
            return QDialog.Accepted

        try:
            win.load_clips([self.c], 0)
            with (
                patch.object(QDialog, "exec", approve),
                patch.object(win.jobs, "transcribe") as asr,
                patch.object(win.jobs, "translate") as translate,
            ):
                win.recognize()
                self.assertEqual(asr.call_args.kwargs["audio_mode"], "music")
                translate.assert_not_called()
                rows = [
                    {"start": i * 1000, "end": i * 1000 + 990, "text": f"line {i}", "tr": ""}
                    for i in range(2)
                ]
                win.finished("whisper", rows)
                translate.assert_called_once_with(win.current, "zh-TW")
                win.finished("translate", ["第一句", "第二句"])
                self.assertEqual([r["tr"] for r in win.rows], ["第一句", "第二句"])
                self.assertTrue(win.current["translated"])
                win.finished("whisper", rows)
                self.assertEqual(translate.call_count, 1)
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(100)

    def test_local_recognition_excludes_google_and_restores_language(self):
        from studio.translate import LOCAL

        win = Studio(home=self.folder)

        def choose(dialog):
            boxes = dialog.findChildren(QCheckBox)
            google = next(b for b in boxes if "Google" in b.text())
            local = next(b for b in boxes if "本機英翻繁中" in b.text())
            language = next(b for b in dialog.findChildren(QComboBox) if b.itemText(0) == "自動偵測")
            language.setCurrentText("日文")
            google.setChecked(True)
            local.setChecked(True)
            self.assertFalse(google.isChecked())
            self.assertEqual(language.currentText(), "英文")
            google.setChecked(True)
            self.assertFalse(local.isChecked())
            self.assertEqual(language.currentText(), "日文")
            local.setChecked(True)
            return QDialog.Accepted

        try:
            win.load_clips([self.c], 0)
            with (
                patch.object(QDialog, "exec", choose),
                patch.object(win.jobs, "transcribe") as asr,
                patch.object(win.jobs, "translate") as translate,
            ):
                win.recognize()
                self.assertEqual(asr.call_args.args[3], "en")
                win.finished("whisper", [{"start": 0, "end": 800, "text": "Hello", "tr": ""}])
                translate.assert_called_once_with(win.current, LOCAL)
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(100)

    def test_declining_short_result_preserves_existing_text(self):
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c], 0)
            win._after_asr = "zh-TW"
            with (
                patch.object(win.player, "duration", return_value=350000),
                patch.object(win, "ask", return_value=False) as ask,
                patch.object(win.jobs, "translate") as translate,
            ):
                win.finished("whisper", [{"start": 5740, "end": 9339, "text": "intro", "tr": ""}])
                ask.assert_called_once()
                translate.assert_not_called()
                self.assertIsNone(win._after_asr)
                self.assertEqual(win.rows[0]["tr"], "Star Ferry")
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(100)

    def test_audio_preview_mix_wave_export_and_undo(self):
        import numpy as np
        import soundfile as sf

        from studio.document import load
        from studio.stems import stem_folder

        folder = stem_folder(self.folder, self.c)
        folder.mkdir(parents=True)
        t = np.arange(88200) / 44100
        music = np.sin(2 * np.pi * 220 * t) * 0.25
        voice = np.sin(2 * np.pi * 480 * t) * 0.3
        for f, y in (("music", music), ("vocals", voice)):
            sf.write(folder / (f + ".flac"), np.stack([y, y], axis=1), 44100, subtype="PCM_24")
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c], 0)
            wait(lambda: win.player.duration() > 0)
            win.show_audio()
            win.select_sound("mix")
            self.assertTrue(win.audio.isMuted())
            self.assertEqual(len(win.stem_players), 2)
            self.assertEqual(win.timeline._audio_label, "伴奏")
            win.voice_slider.setValue(35)
            win.player.setPlaybackRate(1.25)
            self.assertEqual(win.timeline._audio_label, "混音")
            self.assertAlmostEqual(win.stem_players[1][1].volume(), 0.35, places=4)
            self.assertAlmostEqual(win.stem_players[1][0].playbackRate(), 1.25, places=4)
            win.mute_toggle()
            self.assertTrue(all(o.isMuted() for _, o in win.stem_players))
            win.undo()
            self.assertFalse(win.current["muted"])
            win.save_to(self.folder / "mix.shimu")
            saved = load(self.folder / "mix.shimu")[0][0]
            self.assertEqual((saved["sound"], saved["voice_level"]), ("mix", 35))
            status = []
            win.jobs.done.connect(lambda k, r: status.append(k))
            win.error = lambda exc: status.append(str(exc))
            target = self.folder / "混音.wav"
            win.jobs.burn(win.current, target, 1, 2000, audio_only=True)
            wait(lambda: status)
            self.assertEqual(status, ["wav"])
            wav, sr = sf.read(target)
            self.assertEqual(sr, 44100)
            np.testing.assert_allclose(wav[:, 0], music + 0.35 * voice, atol=1e-5)
            win.select_sound("voice")
            self.assertTrue(win.stem_players[0][1].isMuted())
            self.assertFalse(win.stem_players[1][1].isMuted())
            win.select_sound("original")
            self.assertFalse(win.stem_players)
            self.assertFalse(win.audio.isMuted())
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(160)

    def test_audio_cache_key_and_legacy_projects(self):
        import json

        from studio.document import ass, dump, load
        from studio.stems import stem_folder

        project = self.folder / "舊專案.shimu"
        old = self.c.copy()
        old.pop("sound")
        old.pop("voice_level")
        project.write_text(dump([old], 0), encoding="utf8")
        self.assertEqual(load(project)[0][0]["sound"], "original")
        self.assertIn(r"\kf100", ass(dict(self.c, animation=2)))
        data = json.loads(project.read_text("utf8"))
        data["clips"][0]["voice_level"] = 101
        project.write_text(json.dumps(data), encoding="utf8")
        with self.assertRaises(ValueError):
            load(project)
        cache = stem_folder(self.folder, self.c)
        with self.video.open("ab") as f:
            f.write(b"123")
        self.assertNotEqual(stem_folder(self.folder, self.c), cache)

    def test_cancel_separation_preserves_original(self):
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c], 0)
            win.select_sound("mix")
            self.assertEqual(win.jobs.kind, "extract")
            win.jobs.cancel()
            wait(lambda: not win.jobs.proc)
            self.assertIsNone(win.pending_audio)
            self.assertEqual(win.current["sound"], "original")
            self.assertIsNone(win.available_stems())
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(100)

    def test_encode(self):
        j = Jobs()
        status = []
        j.done.connect(lambda *args: status.append(args))
        self.c.update(mode=1, translated=True)
        out = self.folder / "燒錄.mp4"
        j.burn(self.c, out, 16 / 9, 2000)
        wait(lambda: status)
        self.assertEqual(status[0][0], "burn", status)
        self.assertGreater(out.stat().st_size, 2000)
        self.assertEqual(self.video.exists(), True)
        j.shutdown()

    def test_cancel_preserves_existing(self):
        j = Jobs()
        status = []
        j.done.connect(lambda *args: status.append(args))
        out = self.folder / "既有影片.mp4"
        out.write_bytes(b"existing")
        j.burn(self.c, out, 16 / 9, 2000)
        j.cancel()
        wait(lambda: status)
        self.assertEqual(status[0][0], "cancel")
        self.assertEqual(out.read_bytes(), b"existing")
        self.assertFalse(list(self.folder.glob("shimu-*")))
        j.shutdown()

    def test_mode_retains_style_per_orientation(self):
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c], 0)
            win.change("margin", 12)
            win.set_mode(1)
            self.assertEqual(win.current["margin"], 20)
            win.change("margin", 26)
            win.change("color", "#ffd54f")
            win.source.setPlainText("兩個版本")
            QTest.qWait(800)
            self.assertIn("兩個版本", win.listing.item(0).text())
            win.set_mode(0)
            self.assertEqual(win.current["margin"], 12)
            self.assertEqual(win.current["color"], "#ffffff")
            self.assertEqual(win.current["rows"][0]["text"], "兩個版本")
            win.set_mode(1)
            self.assertEqual(win.current["margin"], 26)
            self.assertEqual(win.current["color"], "#ffd54f")
        finally:
            win.flush()
            win.dirty = False
            win.close()
            QTest.qWait(240)

    def test_workspace(self):
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c, clip(self.video)], 0)
            wait(lambda: win.player.duration() > 0)
            win.select(0)
            win.source.setPlainText("搭船去中環")
            win.flush()
            self.assertEqual(win.current["rows"][0]["text"], "搭船去中環")
            win.undo()
            self.assertEqual(win.current["rows"][0]["text"], "天星小輪")
            win.redo()
            win.activate(1)
            self.assertFalse(win.current["rows"])
            win.activate(0)
            self.assertEqual(win.current["rows"][0]["text"], "搭船去中環")
            win.set_mode(2)
            self.assertTrue(win.current["translated"])
            win.seek(350)
            wait(lambda: not win.monitor.frame.isNull())
            win.save_to(self.folder / "稿件.shimu")
            self.assertIn("搭船去中環", (self.folder / "稿件.shimu").read_text(encoding="utf8"))
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(150)

    def test_uncommitted_and_overlapping(self):
        from studio.document import load

        win = Studio(home=self.folder)
        try:
            self.c["rows"].append({"start": 1000, "end": 1200, "text": "第二句", "tr": "B"})
            win.load_clips([self.c], 0)
            wait(lambda: not win.monitor.frame.isNull())
            win.select(0)
            win.fields[1].setText("00:00:01.900")
            win.fields[1].setModified(True)
            path = self.folder / "time.shimu"
            win.save_to(path)
            self.assertEqual(load(path)[0][0]["rows"][0]["end"], 1900)
            self.assertEqual(win.active_index(1400), 0)
            win.loop.setChecked(True)
            win.seek(1400)
            win.divide()
            self.assertEqual(len(win.rows), 2)
            win.player.play()
            win.source.setPlainText("修改了")
            self.assertFalse(win.player.isPlaying())
        finally:
            win.flush()
            win.dirty = False
            win.close()
            QTest.qWait(200)

    def test_reopen_same_path(self):
        win = Studio(home=self.folder)
        try:
            win.load_clips([self.c], 0)
            path = self.folder / "重開.shimu"
            win.save_to(path)
            win.source.setPlainText("修改")
            win.confirm = lambda: win.save()
            win.open_project(path)
            self.assertEqual(win.rows[0]["text"], "修改")
        finally:
            win.dirty = False
            win.close()
            QTest.qWait(300)
