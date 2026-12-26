import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from studio.document import clip, dump, load
from studio.llm import (
    DEFAULTS,
    ModelError,
    Translator,
    eligible,
    fidelity,
    local_models,
)
from studio.translation_ui import TranslationStudio, apply_draft, payload
from studio.window import Studio

app = QApplication.instance() or QApplication([])


class LocalAI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name)
        self.c = clip(self.d / "preview.mp4")
        self.rows = self.c["rows"] = [
            {"text": "I am here", "tr": "", "start": i * 2000, "end": i * 2000 + 1900} for i in range(7)
        ]
        self.cfg = dict(DEFAULTS, context=False, proof=False)
        quiet = patch("studio.llm.signal")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_detect_local_only(self):
        choices = local_models(
            {
                "models": [
                    {"name": "llama3.1:8b"},
                    {"name": "embed-v2"},
                    {"name": "cloud-only"},
                    {"name": "remote", "remote_host": "other-host"},
                    {"name": "qwen2.5:latest"},
                ]
            }
        )
        self.assertEqual(choices, ["qwen2.5:latest", "llama3.1:8b"])
        self.assertIn("第一人稱", fidelity("Why'd I follow you?", "你為何要走？"))
        self.assertIn("外文", fidelity("No more rain", "No more rain"))
        self.assertIn("輸贏", fidelity("I never take an L", "我從不放假"))
        self.assertFalse(fidelity("Never taking L’s", "我從不認輸"))
        self.assertIn("口語", fidelity("Yeah, it's late", "Yeah，太晚了"))
        self.assertIn("逐字", fidelity("This is the part where I cry", "這是我哭泣的部分"))

    def test_protected_cues_keep_timestamps_and_translation(self):
        self.rows[0].update(locked=True, tr="保留")
        self.rows[1].update(manual=True, tr="手動")
        self.rows[2]["text"] = " "
        self.assertEqual(eligible(self.rows), [3, 4, 5, 6])
        apply_draft(self.rows, {"1": "改", "2": "改", "4": "譯文"}, {"4": "核對人稱"})
        self.assertEqual([r["tr"] for r in self.rows[:4]], ["保留", "手動", "", "譯文"])
        self.assertEqual(self.rows[3]["start"], 6000)
        self.c["ai_notes"] = "專有名詞"
        file = self.d / "a.shimu"
        file.write_text(dump([self.c], 0), "utf8")
        self.assertEqual(load(file)[0][0], self.c)
        apply_draft(self.rows, {"1": "改", "2": "改"}, {}, False)
        self.assertEqual([r["tr"] for r in self.rows[:2]], ["保留", "改"])

    def test_context_repeated_text_and_review_schema(self):
        def respond(route, data=None):
            if route == "tags":
                return {"models": [{"name": DEFAULTS["model"]}]}
            schema = data["format"]
            keys = schema["required"]
            if "情境" in keys:
                return {"message": {"content": json.dumps({k: "故事摘要" for k in keys})}}
            self.assertIn("故事摘要", data["messages"][-1]["content"])
            self.assertEqual(keys, ["1", "2"])
            reply = {"2": "第二句", "1": "第一句"}
            if schema["properties"]["1"]["type"] == "object":
                reply = {
                    "1": {"譯文": "第一句", "校對意見": "OK"},
                    "2": {"譯文": "修訂版", "校對意見": "核對語意"},
                }
            return {"message": {"content": json.dumps(reply)}}

        with patch("studio.llm.request", side_effect=respond):
            result = Translator(payload(self.rows[:2], DEFAULTS), self.d).run()
        self.assertEqual(result["translations"], {"1": "第一句", "2": "修訂版"})
        self.assertEqual(result["flags"], {"2": "核對語意"})

    def test_partial_result_retries_then_resumes(self):
        rows = self.rows * 2
        count = 0

        def respond(route, data=None):
            nonlocal count
            if route == "tags":
                return {"models": [{"name": DEFAULTS["model"]}]}
            count += 1
            keys = data["format"]["required"]
            if count in (2, 3):
                keys = keys[:-1]
            return {"message": {"content": json.dumps({k: "本機翻譯" for k in keys})}}

        spec = payload(rows, self.cfg)
        with patch("studio.llm.request", side_effect=respond):
            with self.assertRaises(ModelError):
                Translator(spec, self.d).run()
            result = Translator(spec, self.d).run()
        self.assertEqual(count, 4)
        self.assertEqual(len(result["translations"]), 14)

    def test_preview_drafts_lock_and_undo(self):
        win = Studio(home=self.d)
        win.load_clips([self.c], 0)
        dialog = None
        try:
            dialog = TranslationStudio(win, autodetect=False)
            dialog.model.addItem(DEFAULTS["model"])
            with patch.object(dialog.jobs, "llm") as launch:
                dialog.run("preview")
                self.assertEqual(launch.call_args.args[0]["indices"], [0, 1, 2, 3, 4])
                dialog.done_job(
                    "llm",
                    {
                        "summary": "主題",
                        "translations": {"1": "第一句", "2": "第二句"},
                        "flags": {},
                        "options": {},
                    },
                )
                self.assertFalse(win.rows[0]["tr"])
                dialog.toggle_lock()
                dialog.apply()
                self.assertEqual(win.rows[0]["tr"], "")
                self.assertTrue(win.rows[0]["locked"])
                self.assertEqual(win.rows[1]["tr"], "第二句")
                win.undo()
                self.assertEqual(win.rows[1]["tr"], "")
        finally:
            if dialog:
                dialog.deleteLater()
            win.dirty = False
            win.close()
            app.processEvents()

    def test_karaoke_ai_carries_on_to_burn(self):
        win = Studio(home=self.d)
        try:
            win.load_clips([self.c], 0)
            win.karaoke_local = win.karaoke_ai = True
            win.karaoke_target = self.d / "out.mp4"
            win.karaoke_before = None
            with patch.object(win.jobs, "llm") as launch, patch.object(win.jobs, "burn") as burn:
                win.next_karaoke()
                launch.assert_called_once()
                win.finished("llm", {"translations": {str(i + 1): "翻譯" for i in range(7)}, "flags": {}})
                burn.assert_called_once()
                self.assertTrue(win.current["translated"])
                self.assertEqual(win.current["sound"], "mix")
        finally:
            win.dirty = False
            win.close()
            app.processEvents()
