import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deep_translator.exceptions import TooManyRequests

from studio.translate import LOCAL, TranslationError, translate


class Translation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.google = self.enter_patch("deep_translator.GoogleTranslator").return_value.translate
        self.sleep = self.enter_patch("studio.translate.time.sleep")
        self.enter_patch("builtins.print")

    def enter_patch(self, name):
        p = patch(name)
        self.addCleanup(p.stop)
        return p.start()

    def test_deduplicates_blanks_and_batches(self):
        lines = [f"line {i}" for i in range(91)] + ["line 0", " "]
        self.google.side_effect = lambda text: text.replace("line", "譯")
        out, _ = translate(lines, "zh-TW", self.folder)
        self.assertEqual(out, [s.strip().replace("line", "譯") for s in lines])
        self.assertEqual(self.google.call_count, 8)
        self.assertEqual(self.sleep.call_count, 7)

    def test_throttle_then_recover(self):
        self.google.side_effect = [TooManyRequests(), TooManyRequests(), "完成"]
        self.assertEqual(translate(["one"], "zh-TW", self.folder)[0], ["完成"])
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [10, 30])

    def test_failure_resumes_only_exact_language_and_source(self):
        lines = [f"line {i}" for i in range(13)]

        def blocked(text):
            if text == "line 12":
                raise TooManyRequests()
            return text.replace("line", "譯")

        self.google.side_effect = blocked
        with self.assertRaisesRegex(TranslationError, "Google"):
            translate(lines, "zh-TW", self.folder)
        self.assertEqual(self.google.call_count, 5)
        self.google.reset_mock()
        self.google.side_effect = lambda text: text.replace("line", "譯")
        out, _ = translate(lines, "zh-TW", self.folder)
        self.assertEqual(out, [f"譯 {i}" for i in range(13)])
        self.google.assert_called_once_with("line 12")
        translate(lines, "fr", self.folder)
        translate(lines + ["other"], "zh-TW", self.folder)
        self.assertEqual(self.google.call_count, 5)

    def test_lost_marker_and_empty_response_cannot_shift_subtitles(self):
        self.google.side_effect = ["[[1002]]B [[1001]]A", "甲", "乙"]
        self.assertEqual(translate(["a", "b", "a"], "zh-TW", self.folder)[0], ["甲", "乙", "甲"])
        self.google.side_effect = ["[[1001]]A", "甲", ""]
        with self.assertRaises(TranslationError):
            translate(["a", "b"], "zh-TW", self.folder)

    def test_local_offline_never_falls_back_to_network(self):
        with patch("studio.translate.local_groups", return_value=[(["a", "b"], ["甲", "乙"])]):
            self.assertEqual(translate(["a", "b", "a"], LOCAL, self.folder)[0], ["甲", "乙", "甲"])
        self.google.assert_not_called()
