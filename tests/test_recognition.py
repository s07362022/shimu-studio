import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from studio.jobs import Jobs, validate_translation
from translation_tool import transcribe_audio_with_whisper


class Recognition(unittest.TestCase):
    def decode(self, kept, auto=True):
        model = Mock()
        info = SimpleNamespace(language="en", duration=350, duration_after_vad=kept)
        first = SimpleNamespace(start=5, end=12, text="intro")
        last = SimpleNamespace(start=288, end=293, text="outro")
        model.transcribe.side_effect = [(iter([first]), info), (iter([first, last]), info)]
        emit = Mock()
        with patch("faster_whisper.WhisperModel", return_value=model):
            result = transcribe_audio_with_whisper(
                "example.wav", use_cuda=False, vad_filter=True, auto_vad=auto, on_segment=emit
            )
        self.assertEqual(len(result["segments"]), emit.call_count)
        return model.transcribe.call_args_list, result["segments"]

    def test_music_is_retried_before_publishing_any_intro(self):
        calls, rows = self.decode(7.328)
        self.assertEqual([c.kwargs["vad_filter"] for c in calls], [True, False])
        self.assertEqual([r["start"] for r in rows], [5, 288])

    def test_dialogue_and_legacy_mode_stay_single_pass(self):
        for kept, auto in [(305, True), (7.328, False)]:
            calls, _ = self.decode(kept, auto)
            self.assertEqual(len(calls), 1)

    def test_music_choice_reaches_worker(self):
        j = Jobs()
        try:
            with patch.object(j, "launch") as launch:
                j.transcribe({"path": "song.mp4"}, 350000, audio_mode="music")
                args = launch.call_args.args[1]
                self.assertEqual(args[args.index("--audio-mode") + 1], "music")
        finally:
            j.shutdown()

    def test_missing_translation_is_not_a_success(self):
        for result in (["甲"], ["甲", " "], ["甲", None], {}, ["甲", "乙", "丙"]):
            with self.assertRaises(ValueError):
                validate_translation(["one", "two"], result)
        validate_translation(["one", "", "two"], ["甲", "", "乙"])
