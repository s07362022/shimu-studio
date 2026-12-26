"""One cancellable, isolated job. Nothing is published until exit status and output are verified."""

import json
import os
import re
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from .document import FFMPEG, ROOT, ass, import_srt, parse, write
from .stems import ready, stem_folder, track_inputs
from .translate import LOCAL


def validate_translation(source, result):
    if not isinstance(result, list) or len(result) != len(source):
        raise ValueError("翻譯回傳的句數不完整，已保留原有字幕。請重新翻譯。")
    for i, (text, translated) in enumerate(zip(source, result), 1):
        if not isinstance(translated, str) or (text.strip() and not translated.strip()):
            raise ValueError(f"第 {i} 句沒有收到譯文，已保留原有字幕。請重新翻譯。")


def python():
    sibling = Path(sys.executable).with_name("python.exe")
    return str(sibling if sibling.exists() else Path(sys.executable))


class Jobs(QObject):
    done = Signal(str, object)
    progress = Signal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc = None
        self.temp = None
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.report)

    def prepare(self, kind, duration=0, folder=None):
        if self.proc:
            raise ValueError("請先等待目前的工作完成")
        self.kind = kind
        self.temp = tempfile.TemporaryDirectory(dir=folder, prefix="shimu-", ignore_cleanup_errors=True)
        self.cwd = Path(self.temp.name)
        self.duration = duration
        self.log = ""
        self.percent = -1
        self.cancelled = False
        self.offline = False
        self.retried = False

    def launch(self, program, args):
        p = QProcess(self)
        self.proc = p
        self.program, self.args = program, args
        p.setWorkingDirectory(str(self.cwd))
        p.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("TEMP", str(self.cwd))
        env.insert("TMP", str(self.cwd))
        if self.offline:
            env.insert("WHISPER_LOCAL_ONLY", "1")
            env.insert("HF_HUB_OFFLINE", "1")
        p.setProcessEnvironment(env)
        p.readyReadStandardOutput.connect(self.drain)
        p.finished.connect(self.finish)
        p.errorOccurred.connect(
            lambda err: self.finish(-1) if err == QProcess.FailedToStart and p is self.proc else None
        )
        self.timer.start()
        self.report()
        p.start(program, args)

    def transcribe(self, c, duration, model="base", lang="", gpu=True, offline=True, audio_mode="auto"):
        self.prepare("whisper", duration)
        self.offline = offline
        args = [
            "-B",
            "-u",
            str(ROOT / "whisper_transcribe_worker.py"),
            "--video",
            c["path"],
            "--out-dir",
            str(self.cwd),
            "--duration",
            str(duration / 1000),
            "--model",
            model,
            "--lang",
            lang,
            "--audio-mode",
            audio_mode,
            "--status-file",
            "state.json",
            "--result-file",
            "result.json",
        ]
        if gpu:
            args.append("--cuda")
        self.launch(python(), args)

    def llm(self, spec, home):
        self.prepare("llm", 100)
        self.offline = True
        write(self.cwd / "llm-input.json", json.dumps(spec, ensure_ascii=False))
        self.launch(python(), ["-B", "-u", str(ROOT / "studio" / "llm.py"), str(Path(home) / "AI 翻譯進度")])

    def translate(self, c, target):
        self.prepare("translate", len(c["rows"]))
        self.offline = target == LOCAL
        source = ["" if r.get("locked") or r.get("manual") else r["text"] for r in c["rows"]]
        write(self.cwd / "source.json", json.dumps(source, ensure_ascii=False))
        args = ["-B", "-u", str(ROOT / "studio" / "translate.py"), target]
        if self.parent() is not None and hasattr(self.parent(), "home"):
            args.append(str(self.parent().home / "翻譯進度"))
        self.launch(python(), args)

    def separate(self, c, home, duration):
        folder = stem_folder(home, c)
        folder.parent.mkdir(exist_ok=True, parents=True)
        self.prepare("extract", duration, folder.parent)
        self.destination = folder
        self.source_clip = c
        self.cache_home = home
        self.launch(
            FFMPEG,
            [
                "-nostdin",
                "-v",
                "error",
                "-progress",
                "pipe:1",
                "-i",
                c["path"],
                "-map",
                "0:a:0",
                "-vn",
                "-af",
                "aresample=44100:async=1:first_pts=0",
                "-ac",
                "2",
                "-c:a",
                "flac",
                "source.flac",
            ],
        )

    def burn(self, c, target, aspect, duration, *, audio_only=False):
        target = Path(target).resolve()
        if target == Path(c["path"]).resolve():
            raise ValueError("請選擇不同的輸出檔名，避免覆蓋原片")
        folder = None
        if c["sound"] != "original" and not c["muted"]:
            if not hasattr(self.parent(), "home"):
                raise ValueError("請在專案內匯出分離音軌。")
            folder = stem_folder(self.parent().home, c)
        extra, mapping = ([], ["-an"]) if c["muted"] else track_inputs(c, folder)
        if audio_only and c["muted"]:
            raise ValueError("請先開啟 A1 聲音軌")
        self.prepare("wav" if audio_only else "burn", duration, target.parent)
        self.target = target
        self.before = self.signature(target)
        if audio_only:
            self.launch(
                FFMPEG,
                [
                    "-nostdin",
                    "-v",
                    "error",
                    "-progress",
                    "pipe:1",
                    "-i",
                    c["path"],
                    *extra,
                    *mapping,
                    "-vn",
                    "-c:a",
                    "pcm_s24le",
                    "-rf64",
                    "auto",
                    "render.wav",
                ],
            )
            return
        portrait = c["mode"] == 1
        write(self.cwd / "captions.ass", ass(c, 9 / 16 if portrait else aspect))
        vf = (
            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,"
            if portrait
            else "pad=ceil(iw/2)*2:ceil(ih/2)*2,"
        )
        audio = mapping if c["muted"] else [*mapping, "-c:a", "aac", "-b:a", "192k"]
        self.launch(
            FFMPEG,
            [
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-progress",
                "pipe:1",
                "-i",
                c["path"],
                *extra,
                "-map",
                "0:v:0",
                *audio,
                "-vf",
                vf + "ass=captions.ass" if c["rows"] else vf.rstrip(","),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "render.mp4",
            ],
        )

    @staticmethod
    def signature(p):
        if not p.exists():
            return None
        s = p.stat()
        return s.st_size, s.st_mtime_ns

    def drain(self):
        if not self.proc:
            return
        self.log = (self.log + bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace"))[-4500:]

    def report(self):
        label = {
            "burn": "正在燒錄 MP4",
            "translate": "線上翻譯中",
            "llm": "正在喚醒本機模型",
            "whisper": "載入辨識模型",
            "extract": "準備立體聲音軌",
            "separate": "Demucs 分離人聲與伴奏",
            "wav": "匯出 WAV",
        }[self.kind]
        ms = 0
        if self.kind == "whisper":
            # On Windows opening the worker's state file can block its atomic rename.
            # Its flushed transcript stream provides the same progress without locking.
            times = re.findall(r"--> (\d\d:\d\d:\d\d,\d\d\d)\]", self.log)
            if times:
                ms = parse(times[-1])
                label = "正在辨識語音"
            elif "抽出 16kHz" in self.log and "抽出完成" not in self.log:
                label = "抽取音訊"
            if "VAD_SPARSE" in self.log:
                label = "偵測到語音過少，改用全片辨識"
            if "改 CPU" in self.log:
                label = "CPU · " + label
            if self.retried:
                label = "CPU · " + label
        else:
            if self.kind == "llm":
                labels = re.findall(r"phase=([^|\r\n]+)\|step=", self.log)
                if labels:
                    label = labels[-1]
            if self.kind == "translate":
                waits = re.findall(r"waiting=(\d+)", self.log)
                if self.offline:
                    label = "本機英翻繁中"
                elif waits and int(waits[-1]):
                    label = f"Google 暫時無法翻譯，等待 {waits[-1]} 秒後重試"
            if self.kind == "separate" and ("device=cpu" in self.log or self.retried):
                label = "CPU · " + label
            ffmpeg = self.kind in ("burn", "extract", "wav")
            matches = re.findall(r"out_time_us=(\d+)" if ffmpeg else r"step=(\d+)", self.log)
            if matches:
                ms = int(matches[-1]) / (1000 if ffmpeg else 1)
        self.progress.emit(label, min(99, int(100 * ms / self.duration)) if self.duration and ms else -1)

    def finish(self, code, *_):
        if not self.proc:
            return
        self.timer.stop()
        self.drain()
        p, self.proc = self.proc, None
        p.deleteLater()
        kind = self.kind
        try:
            if self.cancelled:
                kind, result = "cancel", "工作已取消"
            elif code != 0:
                if kind == "separate" and not self.retried and "device=cuda" in self.log:
                    self.retried = True
                    self.log = ""
                    self.launch(self.program, [*self.args, "--cpu"])
                    return
                if kind == "extract":
                    raise RuntimeError("音軌讀取失敗，請確認影片有聲音、磁碟空間足夠。\n" + self.log[-240:])
                if self.kind in ("translate", "separate", "llm") and "error=" in self.log:
                    raise RuntimeError(self.log.rsplit("error=", 1)[-1].strip())
                if (
                    self.kind == "whisper"
                    and "--cuda" in self.args
                    and "cpu_retry" not in self.log
                    and not (self.cwd / "result.json").exists()
                ):
                    self.retried = True
                    self.launch(self.program, [a for a in self.args if a != "--cuda"])
                    return
                raise RuntimeError(self.log.strip()[-900:] or p.errorString())
            elif kind == "extract":
                self.kind, self.duration, self.log = "separate", 100, ""
                self.launch(python(), ["-B", "-u", str(ROOT / "studio" / "separate.py")])
                return
            elif kind == "separate":
                folder = self.cwd / "result"
                if not ready(folder) or self.destination != stem_folder(self.cache_home, self.source_clip):
                    raise ValueError("音軌不完整或原片已變更，請重新分離。")
                if not ready(self.destination):
                    if self.destination.exists():
                        self.destination.rename(
                            self.destination.with_name(self.destination.name + "-old-" + self.cwd.name)
                        )
                    folder.rename(self.destination)
                result = self.destination
            elif kind in ("burn", "wav"):
                output = self.cwd / ("render.wav" if kind == "wav" else "render.mp4")
                if not output.stat().st_size or self.signature(self.target) != self.before:
                    raise ValueError("輸出為空，或目的檔案已被其他程式變更。請改用新檔名。")
                os.replace(output, self.target)
                result = self.target
            elif kind == "llm":
                result = json.loads((self.cwd / "llm-result.json").read_text(encoding="utf-8"))
                spec = json.loads((self.cwd / "llm-input.json").read_text(encoding="utf-8"))
                if not isinstance(result, dict) or not isinstance(result.get("translations"), dict):
                    raise ValueError("AI 回覆格式錯誤，已保留原稿。")
                if spec["mode"] not in ("explain", "variants"):
                    texts = result["translations"]
                    if set(texts) != {str(i + 1) for i in spec["indices"]} or any(
                        not isinstance(v, str) or not v.strip() for v in texts.values()
                    ):
                        raise ValueError("AI 回傳的字幕編號或譯文不完整，已保留原稿。")
            elif kind == "translate":
                result = json.loads((self.cwd / "translation.json").read_text(encoding="utf-8"))
                validate_translation(
                    json.loads((self.cwd / "source.json").read_text(encoding="utf-8")), result
                )
            else:
                d = json.loads((self.cwd / "result.json").read_text(encoding="utf-8"))
                if not d.get("segment_count"):
                    raise ValueError("沒有辨識出語音，請確認原音與所選語言")
                result = import_srt(d["srt_path"])
                if len(result) != d["segment_count"]:
                    raise ValueError("辨識結果與字幕句數不符，已保留原有字幕。")
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as e:
            kind, result = "error", str(e)
        self.temp.cleanup()
        self.temp = None
        self.done.emit(kind, result)

    def cancel(self):
        if self.proc:
            self.cancelled = True
            self.proc.kill()

    def shutdown(self):
        self.timer.stop()
        p = self.proc
        self.cancel()
        if p:
            p.waitForFinished(3500)
        if self.temp:
            self.temp.cleanup()
