"""Studio project format. All time values are integer milliseconds."""

import json
import re
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = str(ROOT / "ffmpeg.exe")
FORMATS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".mts", ".m2ts")
MODES = ("長片校稿", "短影音", "雙語課程")
FONTS = ("Microsoft JhengHei", "Noto Sans TC", "Noto Sans TC Black", "Arial", "KaiTi")
COLORS = ("#ffffff", "#ffe19f", "#bda6ff", "#7ce7dc", "#ffd54f")


def clip(path):
    return {
        "path": str(path),
        "rows": [],
        "ai_notes": "",
        "mode": 0,
        "original": True,
        "translated": False,
        "reverse": False,
        "position": 0,
        "font": FONTS[1],
        "size": 64,
        "color": COLORS[0],
        "margin": 9,
        "outline": 3,
        "animation": 0,
        "muted": False,
        "sound": "original",
        "voice_level": 0,
        "other_style": {},
    }


STYLE_KEYS = ("font", "size", "color", "margin", "outline", "animation")


def switch_mode(c, mode):
    if (mode == 1) != (c["mode"] == 1):
        previous = {k: c[k] for k in STYLE_KEYS}
        defaults = clip(c["path"])
        defaults["margin"] = 20 if mode == 1 else 9
        for k in STYLE_KEYS:
            c[k] = c["other_style"].get(k, defaults[k])
        c["other_style"] = previous
    c.update(mode=mode, original=True, translated=mode == 2)


def clock(ms):
    s, m = divmod(max(0, round(ms)), 1000)
    h, s = divmod(s, 3600)
    return f"{h:02}:{s // 60:02}:{s % 60:02}.{m:03}"


def parse(value):
    m = re.fullmatch(r"(?:(\d+):)?([0-5]?\d):([0-5]?\d)(?:[.,](\d{1,3}))?", value.strip())
    if not m:
        raise ValueError("請使用 00:00:00.000 格式")
    h, mm, s, f = m.groups()
    return (int(h or 0) * 3600 + int(mm) * 60 + int(s)) * 1000 + int((f or "").ljust(3, "0"))


def write(path, text):
    f = QSaveFile(str(path))
    data = text.encode("utf-8")
    if not f.open(QIODevice.WriteOnly) or f.write(data) != len(data) or not f.commit():
        raise OSError(f"{path}\n{f.errorString()}")


def dump(clips, index):
    return json.dumps({"version": 1, "clips": clips, "index": index}, ensure_ascii=False)


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("clips"), list)
        or not data["clips"]
    ):
        raise ValueError("無法讀取此版本的拾幕專案")
    clips = []
    for raw in data["clips"]:
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("path"), str)
            or Path(raw["path"]).suffix.lower() not in FORMATS
        ):
            raise ValueError("無效的影片路徑")
        c = clip(raw["path"])
        for k, v in c.items():
            if type(raw.get(k, v)) is not type(v):
                raise ValueError(f"專案欄位格式錯誤 {k}")
            c[k] = raw.get(k, v)
        if (
            c["mode"] not in range(3)
            or c["sound"] not in ("original", "mix", "voice")
            or not 0 <= c["voice_level"] <= 100
            or not 0 <= c["position"] < 360000000
            or set(c["other_style"]) - set(STYLE_KEYS)
            or any(type(v) != type(c[k]) for k, v in c["other_style"].items())
        ):
            raise ValueError("專案設定超出範圍")
        for cfg in (c, {**c, **c["other_style"]}):
            if (
                cfg["font"] not in FONTS
                or cfg["color"] not in COLORS
                or not 24 <= cfg["size"] <= 96
                or not 2 <= cfg["margin"] <= 38
                or not 0 <= cfg["outline"] <= 8
                or cfg["animation"] not in range(3)
            ):
                raise ValueError("字幕樣式設定超出範圍")
        prev = -1
        for r in c["rows"]:
            if not (
                isinstance(r, dict)
                and type(r.get("start")) is int
                and type(r.get("end")) is int
                and prev <= r["start"]
                and 0 <= r["start"] < r["end"] < 360000000
                and all(isinstance(r.get(k), str) for k in ("text", "tr"))
                and all(type(r.get(k, False)) is bool for k in ("manual", "locked"))
                and isinstance(r.get("review", ""), str)
            ):
                raise ValueError("專案中有無效的字幕或時間碼")
            prev = r["start"]
        clips.append(c)
    idx = data.get("index", 0)
    if type(idx) is not int or not 0 <= idx < len(clips):
        raise ValueError("無效的影片索引")
    return clips, idx


def import_srt(path):
    from translation_tool import read_srt_file_as_segments

    entries = read_srt_file_as_segments(str(path))
    rows = [
        {
            "start": round(e["start"] * 1000),
            "end": round(e["end"] * 1000),
            "text": e["text"].strip(),
            "tr": "",
        }
        for e in entries
    ]
    if not rows or any(r["start"] >= r["end"] for r in rows):
        raise ValueError("找不到有效字幕，請確認時間碼與 UTF-8 編碼")
    return sorted(rows, key=lambda r: r["start"])


def split(r, ms):
    if not r["start"] + 50 <= ms <= r["end"] - 50:
        raise ValueError("請將播放頭移到句子中間，兩段都須至少 0.05 秒")
    a, b = dict(r, end=ms), dict(r, start=ms)
    ratio = (ms - r["start"]) / (r["end"] - r["start"])
    for key in ("text", "tr"):
        t = r[key]
        points = [m.start() for m in re.finditer(r"\s+", t) if 0 < m.start() < len(t) - 1]
        i = round(ratio * len(t))
        i = min(points, key=lambda j: abs(j - i)) if points else max(1, min(len(t) - 1, i))
        a[key], b[key] = t[:i].rstrip(), t[i:].lstrip()
    return [a, b]


def merge(a, b):
    r = dict(a, end=max(a["end"], b["end"]))
    for key in ("manual", "locked"):
        if b.get(key):
            r[key] = True
    for k in ("text", "tr"):
        left, right = a[k].rstrip(), b[k].lstrip()
        space = " " if left and right and left[-1].isascii() and right[0].isascii() else ""
        r[k] = left + space + right
    return r


def lines(c, r):
    out = [
        (r[k].strip(), tr)
        for k, tr, flag in (("text", False, "original"), ("tr", True, "translated"))
        if c[flag] and r[k].strip()
    ]
    return out[::-1] if c["reverse"] else out


def problems(c):
    found = {}
    last = 0
    for i, r in enumerate(c["rows"]):
        if r["start"] < last:
            found[i] = "與前一句重疊"
        elif c["original"] and not r["text"].strip():
            found[i] = "原文空白"
        elif c["translated"] and not r["tr"].strip():
            found[i] = "缺少譯文"
        elif (r["end"] - r["start"]) < 350:
            found[i] = "顯示過短"
        if r.get("review"):
            found.setdefault(i, r["review"])
        last = r["end"]
    return found


def visible(c):
    for r in c["rows"]:
        parts = lines(c, r)
        if parts:
            yield r, parts


def srt(c):
    out = []
    for i, (r, parts) in enumerate(visible(c), 1):
        times = (clock(r["start"]) + " --> " + clock(r["end"])).replace(".", ",")
        text = "\n".join(re.sub(r"\n\s*\n", "\n", s) for s, _ in parts)
        out.append(f"{i}\n{times}\n{text}\n")
    if not out:
        raise ValueError("所選字幕軌沒有可匯出的內容")
    return "\n".join(out)


def canvas(aspect):
    return round(1080 * aspect), 1080


def ass(c, aspect=16 / 9):
    w, h = canvas(aspect)
    # ASS sizes are line heights, while the Qt monitor uses pixel-sized em units.
    factor = 1.43 if c["font"].startswith("Noto") else 1.18
    sz = c["size"] * factor * (0.78 if c["mode"] == 1 else 1)

    def color(hexcode):
        return "&H00" + hexcode[5:7] + hexcode[3:5] + hexcode[1:3]

    rows = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "WrapStyle: 0",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{c['font']},{round(sz)},{color(c['color'])},&H00FFFFFF,&H00121116,&H80000000,-1,0,0,0,100,100,0,0,1,{c['outline']},0,2,{round(w * 0.06)},{round(w * 0.06)},{round(h * c['margin'] / 100)},1",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    def stamp(ms):
        return clock(ms)[1:-1] if ms < 36000000 else clock(ms)[:-1]

    for r, parts in visible(c):
        text = []
        for s, tr in parts:
            safe = s.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", r"\N")
            style = r"{\fs" + str(round(sz * 0.84)) + r"\c&H9FE1FF&}" if tr else r"{\r}"
            if c["animation"] == 2 and (not tr or not c["original"]):
                # One continuous karaoke sweep per cue, not inferred word timings.
                duration = max(1, round((r["end"] - r["start"]) / 10))
                style += r"{\1c&HDCFF63&\2c&HFFFFFF&\kf" + str(duration) + "}"
            text.append(style + safe)
        body = (r"{\fad(130,130)}" if c["animation"] else "") + r"\N".join(text)
        rows.append(
            f"Dialogue: 0,{stamp(r['start'])},{stamp(max(r['end'], r['start'] + 10))},Default,,0,0,0,,{body}"
        )
    return "\n".join(rows) + "\n"
