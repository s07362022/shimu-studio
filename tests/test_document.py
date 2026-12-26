import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from studio.document import (
    ass,
    clip,
    clock,
    dump,
    import_srt,
    lines,
    load,
    merge,
    parse,
    problems,
    split,
    srt,
    write,
)


class Documents(unittest.TestCase):
    def setUp(self):
        self.c = clip("香港.mp4")
        self.c["rows"] = [{"start": 987, "end": 3123, "text": "搭天星小輪", "tr": "Star Ferry"}]

    def test_edits_roundtrip(self):
        c = self.c
        c["rows"][0]["text"] = "前往中環"
        with TemporaryDirectory() as td:
            project = Path(td) / "校稿.shimu"
            write(project, dump([c], 0))
            movies, idx = load(project)
            self.assertEqual((movies, idx), ([c], 0))
            sub = project.with_suffix(".srt")
            write(sub, srt(c))
            self.assertEqual(import_srt(sub)[0]["text"], "前往中環")
            self.assertIn("前往中環", ass(c))
            self.assertNotIn("搭天星小輪", ass(c))

    def test_split_merge(self):
        rows = self.c["rows"]
        halves = split(rows[0], 2000)
        self.assertEqual(halves[1]["start"], halves[0]["end"])
        self.assertEqual(merge(*halves), rows[0])
        with self.assertRaises(ValueError):
            split(rows[0], -1)
        self.assertEqual(parse(clock(3654123)), 3654123)

    def test_layers(self):
        c = self.c
        c.update(mode=2, translated=True, reverse=True)
        self.assertEqual(lines(c, c["rows"][0]), [("Star Ferry", True), ("搭天星小輪", False)])
        self.assertIn("Star Ferry\n搭天星小輪", srt(c))
        self.assertIn("Star Ferry", ass(c))
        c.update(original=False)
        self.assertNotIn("搭天星小輪", srt(c))
        c["rows"][0]["tr"] = ""
        self.assertTrue(problems(c))
        with self.assertRaises(ValueError):
            srt(c)

    def test_corrupt(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "bad.shimu"
            write(path, '{"version":1,"clips":[]}')
            with self.assertRaises(ValueError):
                load(path)
