import os
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QElapsedTimer, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollBar

from studio.timeline import Timeline

FFMPEG = Path(__file__).resolve().parents[1] / "ffmpeg.exe"


class TimelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.t = Timeline()
        self.addCleanup(self.t.close)
        self.addCleanup(self.t.shutdown)
        self.rows = [
            {"start": 0, "end": 3000, "text": "原文", "tr": "test"},
            {"start": 3000, "end": 15000, "text": "文字", "tr": ""},
        ]
        self.t.set_rows(self.rows, 0)
        self.t.resize(1440, 236)
        self.t.show()
        self.app.processEvents()

    def test_click_tracks_and_ruler(self):
        selected, seek = [], []
        self.t.selected.connect(selected.append)
        self.t.seek.connect(seek.append)
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(260, 110))
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(540, 60))
        self.assertEqual(selected, [0, 1])
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(788, 16))
        self.assertAlmostEqual(seek[-1], 7500, delta=25)

    def test_trim_only_on_release_does_not_mutate_row(self):
        edits = []
        self.t.trimmed.connect(lambda *args: edits.append(args))
        QTest.mousePress(self.t, Qt.LeftButton, pos=QPoint(407, 62))
        QTest.mouseMove(self.t, QPoint(323, 62))
        self.assertEqual(edits, [])
        QTest.mouseRelease(self.t, Qt.LeftButton, pos=QPoint(323, 62))
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0][:2], (0, 0))
        self.assertAlmostEqual(edits[0][2], 2000, delta=50)
        self.assertEqual(self.rows[0]["end"], 3000)

    def test_follow_zoom_and_pan(self):
        self.t.set_tracks(False, True, False)
        self.t.set_zoom(100)
        self.t.set_position(15000)
        bar = self.t.findChild(QScrollBar)
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(0)
        self.assertEqual(bar.value(), 0)
        self.t.set_zoom(0)
        self.assertFalse(bar.isVisible())

    @unittest.skipUnless(FFMPEG.exists(), "Bundled ffmpeg required")
    def test_preview_and_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "媒體 test.mp4"
            subprocess.run(
                [
                    str(FFMPEG),
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=red:s=160x90:d=1",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=d=1",
                    str(path),
                ],
                check=True,
            )
            self.t.set_media(str(path), 1000)
            self.t.set_media("", 0)
            self.t.set_media(str(path), 1000)
            timer = QElapsedTimer()
            timer.start()
            image = None
            while timer.elapsed() < 8000:
                QTest.qWait(30)
                image = next(
                    (img for img in self.t._images.values() if img is not None and not img.isNull()), None
                )
                if image is not None and self.t._peaks:
                    break
            self.assertIsNotNone(image)
            self.assertEqual((image.width(), image.height()), (144, 100))
            self.assertGreater(max(self.t._peaks), 0)
            self.t.set_media("", 0)
            self.assertFalse(self.t._images or self.t._peaks)
            self.t.shutdown()

    def test_render_selection_translation_and_playhead(self):
        self.t.set_position(6000)
        image = self.t.grab().toImage().scaled(self.t.size())
        self.assertEqual(image.pixelColor(380, 66).name(), "#bba5fc")
        self.assertEqual(image.pixelColor(380, 102).name(), "#1f4553")
        # Sample at native resolution so fractional Windows scaling doesn't blend the line.
        raw = self.t.grab().toImage()
        ratio = raw.devicePixelRatio()
        self.assertEqual(raw.pixelColor(int(662 * ratio), int(170 * ratio)).name(), "#ff896f")

    def test_last_drawn_cue_receives_click_in_overlap(self):
        self.rows[1]["start"] = 1000
        self.t.set_rows(self.rows, 0)
        selected = []
        self.t.selected.connect(selected.append)
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(320, 62))
        self.assertEqual(selected, [1])

    def test_right_margin_does_not_seek_or_select(self):
        events = []
        self.t.seek.connect(events.append)
        self.t.selected.connect(events.append)
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(1418, 16))
        self.t.set_zoom(80)
        QTest.mouseClick(self.t, Qt.LeftButton, pos=QPoint(1430, 62))
        self.assertEqual(events, [])

    def test_playback_reuses_background_until_content_changes(self):
        from unittest.mock import patch

        self.t.set_rows(self.rows, 0)
        with patch.object(self.t, "_draw_captions", wraps=self.t._draw_captions) as paint:
            self.t.grab()
            for pos in (500, 1250, 5600):
                self.t.set_position(pos)
                self.t.grab()
            self.assertEqual(paint.call_count, 1)
            self.t.set_rows(self.rows, 1)
            self.t.grab()
            self.t.set_tracks(True, False, True)
            self.t.grab()
            self.t.set_zoom(75)
            self.t.grab()
            self.t.findChild(QScrollBar).setValue(0)
            self.t.grab()
            self.assertEqual(paint.call_count, 5)
