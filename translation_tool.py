# -*- coding: utf-8 -*-
"""
視窗翻譯工具：文字翻譯、人聲/伴奏分離（Demucs）、影片語音轉字幕並燒錄
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox
import os
import re
import json
import subprocess
import tempfile
import queue
import threading
import time
import traceback
import gc
import sys
import faulthandler
from collections.abc import Callable


def _configure_utf8_stdio() -> None:
    """Keep parent/worker console text as UTF-8 on Windows."""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleCP(65001)
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_configure_utf8_stdio()

# 長片不在即時預覽框塞入全部字幕，避免 Tk Text 記憶體過大
SEGMENT_PREVIEW_MAX_LINES = 120

# ==========================================
# 系統路徑與 FFmpeg 設定
# ==========================================
if getattr(sys, "frozen", False):
    application_path = os.path.dirname(sys.executable)
else:
    application_path = os.path.dirname(os.path.abspath(__file__))

current_dir = application_path


def append_session_log(message: str) -> None:
    """寫入 output/translation_tool.log（不依賴 Tk，程序閃退後仍可查）。"""
    try:
        log_dir = os.path.join(current_dir, "output")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "translation_tool.log")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _find_ffmpeg_dir() -> str | None:
    """尋找 ffmpeg.exe 所在目錄：程式同目錄、上一層、或同層 ffmpeg* 資料夾（含 bin）。"""
    candidates = [
        application_path,
        os.path.dirname(application_path),
    ]
    parent = os.path.dirname(application_path)
    try:
        for name in os.listdir(parent):
            if name.lower().startswith("ffmpeg"):
                path = os.path.join(parent, name)
                if os.path.isdir(path):
                    candidates.append(path)
                    bin_path = os.path.join(path, "bin")
                    if os.path.isdir(bin_path):
                        candidates.append(bin_path)
    except OSError:
        pass
    for folder in candidates:
        exe_path = os.path.join(folder, "ffmpeg.exe")
        if os.path.isfile(exe_path):
            return folder
    return None


_ffmpeg_dir = _find_ffmpeg_dir()
_path_env = os.environ.get("PATH", "")
if _ffmpeg_dir and _ffmpeg_dir not in _path_env:
    _path_env = _ffmpeg_dir + os.pathsep + _path_env if _path_env else _ffmpeg_dir
if application_path not in _path_env:
    _path_env = _path_env + os.pathsep + application_path if _path_env else application_path
os.environ["PATH"] = _path_env

# ==========================================
# 人聲/伴奏分離：Demucs（品質優於 Spleeter）
# ==========================================
DEMUCS_MODEL = "htdemucs_ft"  # 推薦：Hybrid Transformer，分離品質最佳


def run_demucs_separation(input_path: str, output_dir: str, model: str = DEMUCS_MODEL) -> None:
    """
    使用 Demucs 分離人聲與伴奏，輸出至 output_dir/<model>/<檔名>/ 下的 vocals.wav、drums.wav 等。
    """
    cmd = [
        sys.executable, "-m", "demucs",
        "-n", model,
        "-o", output_dir,
        input_path,
    ]
    subprocess.run(cmd, check=True, capture_output=False)


def translate_text(source_text: str, source_lang: str, target_lang: str) -> str:
    """使用 deep_translator 翻譯文字。"""
    from deep_translator import GoogleTranslator
    if not source_text or not source_text.strip():
        return ""
    source = "auto" if source_lang == "自動偵測" else source_lang
    translator = GoogleTranslator(source=source, target=target_lang)
    translated = translator.translate(source_text.strip())
    if translated is None:
        return ""
    return str(translated).strip()


def _sec_to_srt_time(sec: float) -> str:
    """秒數轉 SRT 時間格式 HH:MM:SS,mmm。"""
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int((sec % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_hms_duration(total_sec: float) -> str:
    """將秒數格式化成 H:MM:SS 或 M:SS（少於一小時）。"""
    total_sec = max(0.0, float(total_sec))
    h = int(total_sec // 3600)
    rem = total_sec - h * 3600
    m = int(rem // 60)
    s = int(rem % 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_minutes_detail(total_sec: float) -> str:
    """將秒數格式化成「約 X.XX 分鐘（Y 秒）」供介面顯示。"""
    total_sec = max(0.0, float(total_sec))
    minutes = total_sec / 60.0
    return f"約 {minutes:.2f} 分鐘（{total_sec:.1f} 秒）"


def get_media_duration_seconds(path: str) -> float | None:
    """
    以 ffprobe 取得影音檔總長度（秒）。若失敗則回傳 None。
    """
    try:
        kwargs: dict = {
            "capture_output": True,
            "text": True,
            "timeout": 120,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            **kwargs,
        )
        if r.returncode != 0 or not (r.stdout or "").strip():
            return None
        return float((r.stdout or "").strip())
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def _ffmpeg_time_hms_to_seconds(h: str, m: str, s: str) -> float:
    """將 ffmpeg stderr 的 time=H:M:S 轉成秒數。"""
    return int(h) * 3600 + int(m) * 60 + float(s)


# faster-whisper 處理一秒音訊約需多少秒的倍率（僅供進度估計，實際依機器差異大）
WHISPER_EST_PROCESSING_RATIO: dict[str, float] = {          # CPU 估計
    "tiny": 0.15, "base": 0.85, "small": 2.2,
    "medium": 6.0, "large-v2": 15.0, "large-v3": 18.0,
}
WHISPER_GPU_PROCESSING_RATIO: dict[str, float] = {          # GPU(CUDA) 估計
    "tiny": 0.05, "base": 0.15, "small": 0.3,
    "medium": 0.7, "large-v2": 1.5, "large-v3": 2.0,
}

# faster-whisper 對這類容器會用 PyAV 在記憶體裡整檔解碼，長影片在第一段字幕出現前可能耗很久且 GPU 仍為 0。
_WHISPER_PREFETCH_AUDIO_EXTENSIONS: frozenset[str] = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".mpeg", ".mpg", ".m4v",
})


def media_should_prefetch_whisper_audio(path: str) -> bool:
    """是否建議先用 ffmpeg 抽出 WAV，再交給 Whisper（跳過 PyAV 長時間解碼）。"""
    return os.path.splitext(path)[1].lower() in _WHISPER_PREFETCH_AUDIO_EXTENSIONS


def extract_audio_wav_16k_mono(media_path: str, out_wav: str) -> None:
    """
    以 ffmpeg 將影音轉成 16kHz 單聲道 WAV。
    Whisper 支援直接餵影片路徑，但 PyAV 逐幀解碼長片時常見「記憶體已吃、CPU/GPU 卻很低」感覺卡住。
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        media_path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        out_wav,
    ]
    kwargs: dict = {"capture_output": True, "text": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    r = subprocess.run(cmd, **kwargs)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(f"ffmpeg 抽出音訊失敗 (code {r.returncode}): {err[:1200]}")


def whisper_hub_cache_dir() -> str:
    """
    faster-whisper 經 Hugging Face Hub 下載之模型的快取根目錄（與 huggingface_hub 一致）。
    - 環境變數 WHISPER_MODEL_DIR：覆寫為自訂資料夾（模型會固定下載在此，方便備份與換機）。
    - 未設定時預設為目前使用者的 HF Hub 快取（Windows 常見於 %USERPROFILE%\\.cache\\huggingface\\hub）。
    """
    override = (os.environ.get("WHISPER_MODEL_DIR") or "").strip()
    if override:
        return os.path.abspath(override)
    try:
        from huggingface_hub.constants import HF_HUB_CACHE

        return HF_HUB_CACHE
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")


def whisper_local_files_only_from_env() -> bool:
    """WHISPER_LOCAL_ONLY=1／true 時只讀本機快取、不向 Hub 下載（須已完整下載含 model.bin）。"""
    return os.environ.get("WHISPER_LOCAL_ONLY", "").strip().lower() in ("1", "true", "yes", "on")


def whisper_vad_filter_enabled() -> bool:
    """預設開啟 VAD 略過靜音片段以加速長片；環境變數 WHISPER_NO_VAD=1 可關閉。"""
    return os.environ.get("WHISPER_NO_VAD", "").strip().lower() not in ("1", "true", "yes", "on")


def _call_transcribe_phase_hook(hook: Callable[[str], None] | None, phase: str) -> None:
    if hook:
        try:
            hook(phase)
        except Exception:
            pass


def _parse_srt_timestamp(ts: str) -> float:
    """將 SRT 時間標記轉成秒（支援 HH:MM:SS,mmm 或逗號／句點毫秒）。"""
    ts = ts.strip().replace(".", ",")
    if "," not in ts:
        raise ValueError(f"無效的時間格式: {ts}")
    main, frac = ts.split(",", 1)
    ms = int((frac + "000")[:3])
    parts = main.split(":")
    if len(parts) == 3:
        h, mi, se = int(parts[0]), int(parts[1]), int(parts[2])
    elif len(parts) == 2:
        h, mi, se = 0, int(parts[0]), int(parts[1])
    else:
        raise ValueError(f"無效的時間格式: {ts}")
    return h * 3600 + mi * 60 + se + ms / 1000.0


def parse_srt_to_segments(srt_text: str) -> list[dict]:
    """
    解析標準 SRT 字串為與 Whisper 相容的 segments（start、end 單位：秒，text：字幕內容）。
    """
    lines = srt_text.replace("\r\n", "\n").strip().lstrip("\ufeff").split("\n")
    segments: list[dict] = []
    i = 0
    n = len(lines)
    time_re = re.compile(
        r"^(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})",
    )
    while i < n:
        while i < n and not lines[i].strip():
            i += 1
        if i >= n:
            break
        if lines[i].strip().isdigit():
            i += 1
            if i >= n:
                break
        time_m = time_re.match(lines[i].strip())
        if not time_m:
            i += 1
            continue
        start_s = _parse_srt_timestamp(time_m.group(1))
        end_s = _parse_srt_timestamp(time_m.group(2))
        i += 1
        text_lines: list[str] = []
        while i < n and lines[i].strip():
            text_lines.append(lines[i])
            i += 1
        body = "\n".join(text_lines).strip()
        if body:
            segments.append({"start": start_s, "end": end_s, "text": body})
        while i < n and not lines[i].strip():
            i += 1
    return segments


def read_srt_file_as_segments(path: str) -> list[dict]:
    """讀取 SRT 檔並解析為 segments。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        return parse_srt_to_segments(f.read())


def _ass_escape_text(text: str) -> str:
    """轉義 ASS 文字中的特殊字元。"""
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", r"\N")
    )


def _sec_to_ass_time(sec: float) -> str:
    """秒數轉 ASS 時間格式 H:MM:SS.cc。"""
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int((sec - int(sec)) * 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _segment_words_to_ass_k_text(words: list[dict], fallback_text: str) -> str:
    """
    將 Whisper words 轉為 ASS karaoke 文字（\\kNN + 詞）。
    若 words 無效則退回整句固定時值。
    """
    parts: list[str] = []
    for w in words or []:
        wt = (w.get("word") or "")
        if not wt:
            continue
        ws = w.get("start")
        we = w.get("end")
        if not isinstance(ws, (int, float)) or not isinstance(we, (int, float)) or we <= ws:
            continue
        dur_cs = max(1, int(round((float(we) - float(ws)) * 100)))
        parts.append(rf"{{\k{dur_cs}}}{_ass_escape_text(wt)}")
    if parts:
        return "".join(parts)
    txt = (fallback_text or "").strip()
    if not txt:
        return ""
    # 沒有逐字時間軸時給固定 2 秒，避免空字幕。
    return rf"{{\k200}}{_ass_escape_text(txt)}"


def build_ktv_ass_content_from_segments(segments: list[dict]) -> str:
    """
    由 Whisper segments（含 words）產生 KTV 用 ASS（僅原文，藍色高亮）。
    """
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        # Primary=藍色(高亮), Secondary=白色(未唱到), Alignment=2(底部中間)
        "Style: KTV,Microsoft JhengHei,58,&H00FFAA44,&H00FFFFFF,&H00202020,&H64000000,"
        "0,0,0,0,100,100,0,0,1,2,0,2,70,70,50,1\n\n"
        "[Events]\n"
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    event_lines: list[str] = []
    for seg in segments:
        start = seg.get("start")
        end = seg.get("end")
        text = (seg.get("text") or "").strip()
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or end <= start:
            continue
        if not text:
            continue
        words = seg.get("words")
        k_text = _segment_words_to_ass_k_text(words if isinstance(words, list) else [], text)
        if not k_text:
            continue
        event_lines.append(
            f"Dialogue: 0,{_sec_to_ass_time(float(start))},{_sec_to_ass_time(float(end))},KTV,,0,0,0,,{k_text}",
        )
    return header + "\n".join(event_lines) + ("\n" if event_lines else "")


def _write_temp_ass(content: str) -> str:
    """將 ASS 內容寫入暫存檔，回傳路徑。"""
    fd, path = tempfile.mkstemp(suffix=".ass", prefix="ktv_", dir=tempfile.gettempdir())
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def _segments_have_word_timestamps(segments: list[dict]) -> bool:
    """檢查 segments 是否至少含一段有效 words 時間軸。"""
    for seg in segments:
        words = seg.get("words")
        if not isinstance(words, list) or not words:
            continue
        for w in words:
            ws = w.get("start")
            we = w.get("end")
            wt = (w.get("word") or "")
            if isinstance(ws, (int, float)) and isinstance(we, (int, float)) and we > ws and wt:
                return True
    return False


def save_segments_srt(segments: list[dict], srt_path: str) -> None:
    """將 segments 寫入 SRT 檔（可在背景執行緒呼叫，不碰 Tk）。"""
    os.makedirs(os.path.dirname(os.path.abspath(srt_path)), exist_ok=True)
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(segments_to_srt(segments))


def segments_to_srt(segments: list[dict]) -> str:
    """將 Whisper 的 segments（含 start, end, text）轉成 SRT 字串。"""
    lines = []
    for i, seg in enumerate(segments, 1):
        start = seg.get("start", 0)
        end = seg.get("end", 0)
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        lines.append(str(i))
        lines.append(f"{_sec_to_srt_time(start)} --> {_sec_to_srt_time(end)}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines)


def _run_ffmpeg_with_progress(
    cmd: list[str],
    *,
    timeout: float | None = None,
    total_duration_sec: float | None,
    on_progress: Callable[[float, float | None], None] | None,
) -> None:
    """
    執行 ffmpeg，從 stderr 解析 time= 並以 on_progress(current_sec, total_or_none) 回報。
    結束且成功時，若已知總長會再回報一次 (total, total)。
    timeout 為 None 時不限制等待時間（長片燒錄可跑完）；若有給秒數則逾時會中斷並送出錯誤。
    """
    popen_kw: dict = {
        "stderr": subprocess.PIPE,
        "stdout": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(cmd, **popen_kw)
    progress_tail = ""
    err_tail = ""
    max_progress_tail_chars = 4096
    max_err_tail_chars = 20000
    state = {"last": 0.0}

    def drain_stderr() -> None:
        nonlocal progress_tail, err_tail
        if proc.stderr is None:
            return
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                chunk_text = chunk.decode("utf-8", errors="replace")
                if chunk_text:
                    # 僅保留錯誤尾段，避免長片 stderr 造成記憶體持續成長。
                    err_tail = (err_tail + chunk_text)[-max_err_tail_chars:]
                if not on_progress:
                    continue
                now = time.monotonic()
                if now - state["last"] < 0.2:
                    continue
                # 僅在尾段找最新 time=，避免每次重掃全部輸出。
                progress_tail = (progress_tail + chunk_text)[-max_progress_tail_chars:]
                times = re.findall(r"time=(\d+):(\d+):(\d+\.\d+)", progress_tail)
                if times:
                    h, m, s = times[-1]
                    cur = _ffmpeg_time_hms_to_seconds(h, m, s)
                    on_progress(cur, total_duration_sec)
                state["last"] = now
        except Exception:
            pass

    reader = threading.Thread(target=drain_stderr, daemon=True)
    reader.start()
    try:
        if timeout is None:
            proc.wait()
        else:
            proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=60)
        except Exception:
            pass
        raise RuntimeError("FFmpeg 執行逾時")
    finally:
        reader.join(timeout=120)

    if proc.returncode != 0:
        err = err_tail.strip()
        raise RuntimeError(f"FFmpeg 回傳錯誤 (code {proc.returncode}):\n{err[:1500]}")

    if on_progress and total_duration_sec is not None and total_duration_sec > 0:
        on_progress(float(total_duration_sec), float(total_duration_sec))


_FFMPEG_ENCODERS_CACHE: str | None = None


def _ffmpeg_encoder_available(encoder_name: str) -> bool:
    """Return whether the local ffmpeg build lists a video encoder."""
    global _FFMPEG_ENCODERS_CACHE
    if _FFMPEG_ENCODERS_CACHE is None:
        kwargs: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 20,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            result = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], **kwargs)
            _FFMPEG_ENCODERS_CACHE = (result.stdout or "") + (result.stderr or "")
        except Exception:
            _FFMPEG_ENCODERS_CACHE = ""
    return encoder_name.lower() in _FFMPEG_ENCODERS_CACHE.lower()


def _subtitle_burn_encoder_plans() -> list[tuple[str, list[str]]]:
    """
    Prefer hardware encoding for burnt-in subtitles.
    Set SUBTITLE_BURN_ENCODER=libx264 to force CPU, or h264_nvenc to force NVENC.
    """
    mode = (os.environ.get("SUBTITLE_BURN_ENCODER") or "auto").strip().lower()
    cpu_plan = (
        "libx264",
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"],
    )
    nvenc_plan = (
        "h264_nvenc",
        [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-rc", "vbr",
            "-cq", "23",
            "-b:v", "0",
            "-pix_fmt", "yuv420p",
        ],
    )
    if mode in ("cpu", "x264", "libx264"):
        return [cpu_plan]
    if mode in ("nvenc", "h264_nvenc"):
        return [nvenc_plan]
    if _ffmpeg_encoder_available("h264_nvenc"):
        return [nvenc_plan, cpu_plan]
    return [cpu_plan]


def _run_subtitle_burn_ffmpeg(
    base_cmd: list[str],
    output_path: str,
    *,
    total_duration_sec: float | None,
    on_progress: Callable[[float, float | None], None] | None,
) -> None:
    """Run a subtitle burn command with the preferred video encoder."""
    plans = _subtitle_burn_encoder_plans()
    last_error: RuntimeError | None = None
    abs_output = os.path.abspath(output_path)
    output_dir = os.path.dirname(abs_output)
    output_base = os.path.basename(abs_output)
    os.makedirs(output_dir, exist_ok=True)
    fd, temp_output = tempfile.mkstemp(
        suffix=".part.mp4",
        prefix=f".{output_base}.",
        dir=output_dir,
    )
    os.close(fd)
    try:
        os.unlink(temp_output)
    except OSError:
        pass
    for index, (encoder_name, encoder_args) in enumerate(plans):
        try:
            if os.path.exists(temp_output):
                os.unlink(temp_output)
        except OSError:
            pass
        cmd = [*base_cmd, *encoder_args, "-c:a", "copy", temp_output]
        append_session_log(f"subtitle burn encoder={encoder_name} cmd={' '.join(cmd)}")
        try:
            _run_ffmpeg_with_progress(cmd, total_duration_sec=total_duration_sec, on_progress=on_progress)
            os.replace(temp_output, abs_output)
            return
        except RuntimeError as e:
            last_error = e
            try:
                if os.path.exists(temp_output):
                    os.unlink(temp_output)
            except OSError:
                pass
            if index >= len(plans) - 1:
                raise
            append_session_log(f"subtitle burn encoder {encoder_name} failed; retrying: {e}")
    if last_error:
        raise last_error


def burn_subtitles_into_video(
    video_path: str,
    srt_path: str,
    output_path: str,
    font_size: int = 16,
    *,
    total_duration_sec: float | None = None,
    on_progress: Callable[[float, float | None], None] | None = None,
) -> None:
    """
    使用 ffmpeg 將 SRT 字幕燒錄進影片，字幕約在下方、字體大小 font_size。
    為避免 Windows 下中文路徑或特殊字元導致 filter 解析失敗，會先將 SRT 寫入暫存檔（僅 ASCII 路徑）再呼叫 ffmpeg。
    """
    with open(srt_path, "r", encoding="utf-8") as f:
        srt_content = f.read()
    # 使用系統暫存目錄、純英文檔名，避免 ffmpeg 在 Windows 下路徑解析錯誤
    fd, temp_srt = tempfile.mkstemp(suffix=".srt", prefix="burn_subs_", dir=tempfile.gettempdir())
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(srt_content)
        # 路徑改為正斜線；Windows 磁碟代號的冒號須跳脫為 \: 否則 filter 解析會失敗
        srt_for_filter = temp_srt.replace("\\", "/")
        if len(srt_for_filter) >= 2 and srt_for_filter[1] == ":":
            srt_for_filter = srt_for_filter[0] + "\\:" + srt_for_filter[2:]
        style = f"FontSize={font_size},MarginV=40"
        filter_arg = f"subtitles='{srt_for_filter}':force_style='{style}'"
        base_cmd = [
            "ffmpeg", "-y", "-i", video_path,
            "-vf", filter_arg,
        ]
        _run_subtitle_burn_ffmpeg(
            base_cmd,
            output_path,
            total_duration_sec=total_duration_sec,
            on_progress=on_progress,
        )
    finally:
        try:
            os.unlink(temp_srt)
        except OSError:
            pass


def _write_temp_srt(srt_content: str) -> str:
    """將 SRT 內容寫入暫存檔，回傳路徑（供 ffmpeg 使用）。"""
    fd, path = tempfile.mkstemp(suffix=".srt", prefix="burn_", dir=tempfile.gettempdir())
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(srt_content)
    return path


def _ffmpeg_subtitles_filter_path(temp_path: str) -> str:
    """將暫存路徑轉成 ffmpeg subtitles filter 可用的字串（正斜線、Windows 冒號跳脫）。"""
    p = temp_path.replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        p = p[0] + "\\:" + p[2:]
    return p


def burn_dual_subtitles_into_video(
    video_path: str,
    srt_content_original: str,
    srt_content_translated: str,
    output_path: str,
    font_size_top: int = 14,
    font_size_bottom: int = 16,
    *,
    total_duration_sec: float | None = None,
    on_progress: Callable[[float, float | None], None] | None = None,
) -> None:
    """
    燒錄雙字幕：原文在上方、譯文在下方。
    原文多用於英文等，譯文為翻譯後（如中文）。兩份 SRT 以內容傳入，避免路徑問題。
    """
    path_orig = _write_temp_srt(srt_content_original)
    path_trans = _write_temp_srt(srt_content_translated)
    try:
        p1 = _ffmpeg_subtitles_filter_path(path_orig)
        p2 = _ffmpeg_subtitles_filter_path(path_trans)
        style_top = f"FontSize={font_size_top},MarginV=90"
        style_bottom = f"FontSize={font_size_bottom},MarginV=40"
        # 先燒原文（較高），再燒譯文（較低）
        filter_arg = f"subtitles='{p1}':force_style='{style_top}',subtitles='{p2}':force_style='{style_bottom}'"
        base_cmd = [
            "ffmpeg", "-y", "-i", video_path,
            "-vf", filter_arg,
        ]
        _run_subtitle_burn_ffmpeg(
            base_cmd,
            output_path,
            total_duration_sec=total_duration_sec,
            on_progress=on_progress,
        )
    finally:
        for p in (path_orig, path_trans):
            try:
                os.unlink(p)
            except OSError:
                pass


def burn_ass_subtitles_into_video(
    video_path: str,
    ass_path: str,
    output_path: str,
    *,
    total_duration_sec: float | None = None,
    on_progress: Callable[[float, float | None], None] | None = None,
) -> None:
    """使用 ASS 濾鏡燒錄字幕（供 KTV 逐字模式使用）。"""
    ass_for_filter = ass_path.replace("\\", "/")
    if len(ass_for_filter) >= 2 and ass_for_filter[1] == ":":
        ass_for_filter = ass_for_filter[0] + "\\:" + ass_for_filter[2:]
    base_cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-vf", f"ass='{ass_for_filter}'",
    ]
    _run_subtitle_burn_ffmpeg(
        base_cmd,
        output_path,
        total_duration_sec=total_duration_sec,
        on_progress=on_progress,
    )


def whisper_cuda_compute_type_candidates() -> list[str]:
    """
    GPU 上 Whisper 載入／推理失敗時可輪換嘗試的 compute_type（環境變數可覆寫）。
    預設含「default」（與 faster-whisper 套件預設一致，常比強制 float16 穩）。
    例：WHISPER_CUDA_COMPUTE_TYPES=default,int8_float16,float32
    """
    raw = (os.environ.get("WHISPER_CUDA_COMPUTE_TYPES") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    return ["default", "int8_float16", "int8"]


def whisper_cuda_device_index() -> int:
    """WHISPER_CUDA_DEVICE_INDEX（預設 0）。筆電雙 GPU 時偶爾需設為 1。"""
    try:
        return max(0, int(os.environ.get("WHISPER_CUDA_DEVICE_INDEX", "0")))
    except ValueError:
        return 0


def _release_cuda_whisper_model(model: object | None) -> None:
    """釋放 Whisper 模型並盡量清空 GPU 快取，避免輪試下一種 compute_type 時 VRAM 耗盡。"""
    if model is not None:
        try:
            del model
        except Exception:
            pass
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.synchronize()
    except Exception:
        pass


def transcribe_audio_with_whisper(
    audio_path: str,
    model_size: str = "base",
    language: str | None = None,
    *,
    word_timestamps: bool = False,
    use_cuda: bool = True,
    on_segment: Callable[[dict], None] | None = None,
    log_progress: bool = True,
    download_root: str | None = None,
    local_files_only: bool | None = None,
    vad_filter: bool | None = None,
    auto_vad: bool = False,
    phase_hook: Callable[[str], None] | None = None,
) -> dict:
    """
    使用 faster-whisper 辨識語音，回傳與原始 Whisper 相容的 result 格式。
    on_segment(seg_dict)：每完成一個片段即時呼叫，可用於即時顯示辨識結果。
    log_progress：為 True 時在終端機顯示 faster-whisper 內建 tqdm 進度（推理階段）。
    download_root：模型快取根目錄；None 時使用 whisper_hub_cache_dir()（含 WHISPER_MODEL_DIR）。
    local_files_only：None 時依環境變數 WHISPER_LOCAL_ONLY；True 時不向 Hub 下載。
    vad_filter：None 時依 whisper_vad_filter_enabled()（預設 True，略過靜音略快）。
    auto_vad：若偵測器只保留不到四分之一的音訊，改用完整音軌，避免濾掉歌聲。
    phase_hook("load_model"|"transcribe")：供 UI／CMD 顯示目前階段。
    """
    from faster_whisper import WhisperModel

    hub_root = download_root if download_root else whisper_hub_cache_dir()
    os.makedirs(hub_root, exist_ok=True)
    lfo = whisper_local_files_only_from_env() if local_files_only is None else local_files_only
    use_vad = whisper_vad_filter_enabled() if vad_filter is None else vad_filter
    transcribe_opts: dict = {
        "log_progress": log_progress,
        "vad_filter": use_vad,
    }
    if language:
        transcribe_opts["language"] = language
    if word_timestamps:
        transcribe_opts["word_timestamps"] = True

    def _segments_from_gen(segments_gen, info) -> dict:
        segments: list[dict] = []
        for seg in segments_gen:
            words = None
            if word_timestamps and seg.words:
                words = [{"word": w.word, "start": w.start, "end": w.end} for w in seg.words]
            seg_dict = {"start": seg.start, "end": seg.end, "text": seg.text, "words": words}
            segments.append(seg_dict)
            if on_segment:
                try:
                    on_segment(seg_dict)
                except Exception:
                    pass
        return {"segments": segments, "language": info.language}

    def _decode(model) -> dict:
        segments_gen, info = model.transcribe(audio_path, **transcribe_opts)
        # The generator is lazy. Decide before iterating so no partial results
        # from the filtered pass reach the UI or the on-disk subtitles.
        if auto_vad and use_vad and info.duration >= 15 and info.duration_after_vad < info.duration * 0.25:
            print("[worker] VAD_SPARSE 改用完整音軌辨識", flush=True)
            del segments_gen
            opts = dict(transcribe_opts, vad_filter=False, word_timestamps=True)
            segments_gen, info = model.transcribe(audio_path, **opts)
        return _segments_from_gen(segments_gen, info)

    def _load_transcribe(device: str, compute_type: str) -> dict:
        """CPU 路徑。"""
        model = None
        try:
            _call_transcribe_phase_hook(phase_hook, "load_model")
            model = WhisperModel(
                model_size,
                device=device,
                compute_type=compute_type,
                download_root=hub_root,
                local_files_only=lfo,
            )
            _call_transcribe_phase_hook(phase_hook, "transcribe")
            return _decode(model)
        finally:
            if model is not None:
                del model

    def _load_transcribe_cuda_once(compute_type: str) -> dict:
        """單次 GPU 嘗試；無論成功失敗都會釋放模型，避免連續 OOM。"""
        model = None
        try:
            _call_transcribe_phase_hook(phase_hook, "load_model")
            model = WhisperModel(
                model_size,
                device="cuda",
                compute_type=compute_type,
                download_root=hub_root,
                local_files_only=lfo,
                device_index=whisper_cuda_device_index(),
            )
            _call_transcribe_phase_hook(phase_hook, "transcribe")
            return _decode(model)
        finally:
            _release_cuda_whisper_model(model)

    if use_cuda:
        cuda_errors: list[str] = []
        dev_msg = f"device_index={whisper_cuda_device_index()}"
        print(f"[辨識] GPU 使用 CUDA {dev_msg}（若錯誤仍請設 WHISPER_CUDA_DEVICE_INDEX=1 試另一張 GPU）", flush=True)
        for ctype in whisper_cuda_compute_type_candidates():
            try:
                print(f"[辨識] GPU 嘗試 compute_type={ctype!r} …", flush=True)
                return _load_transcribe_cuda_once(ctype)
            except Exception as e:
                cuda_errors.append(f"{ctype}: {type(e).__name__}: {e}")
                continue
        detail = " | ".join(cuda_errors)
        raise RuntimeError(f"CUDA 已輪試 compute_type 仍失敗：{detail}") from None

    return _load_transcribe("cpu", "int8")


def _get_cuda_info() -> str | None:
    """
    以 ctranslate2（faster-whisper 實際使用的後端）偵測 CUDA 可用性。
    額外嘗試用 torch 取得顯卡名稱與 VRAM 供顯示用（非必要）。
    回傳描述字串；不可用時回傳 None。
    """
    try:
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
        if n == 0:
            return None
    except Exception:
        return None
    # ctranslate2 確認有 CUDA，嘗試取得顯卡詳細資訊
    try:
        import torch
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            vram_mb = torch.cuda.get_device_properties(0).total_memory // 1024 // 1024
            return f"{name}（{vram_mb} MB VRAM）"
    except Exception:
        pass
    return f"CUDA 裝置 ×{n}"


# ==========================================
# UI 設定
# ==========================================
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

# 翻譯用語言列表（常用）
LANG_LIST = [
    "自動偵測", "zh-TW", "zh-CN", "en", "ja", "ko", "es", "fr", "de", "ru", "th", "vi", "id", "ar", "pt", "it",
]

# Whisper 辨識語言：介面顯示文字 -> 傳入 transcribe 的 language（None 表示自動偵測）
WHISPER_ASR_LANG_LABEL_TO_CODE: dict[str, str | None] = {
    "自動偵測": None,
    "中文": "zh",
    "英文": "en",
    "日文": "ja",
    "韓文": "ko",
}
WHISPER_ASR_LANG_LABELS: list[str] = list(WHISPER_ASR_LANG_LABEL_TO_CODE.keys())


class TranslationToolApp(ctk.CTk):
    """主視窗：翻譯 + 人聲/音樂分離。"""

    def __init__(self):
        super().__init__()

        self.title("翻譯工具 · 人聲分離 · 影片字幕")
        self.geometry("820x720")
        self.minsize(720, 620)

        self.input_path_var = tk.StringVar()
        self.output_path_var = tk.StringVar(value=os.path.join(current_dir, "output"))
        self.demucs_model_var = tk.StringVar(value=DEMUCS_MODEL)
        # 影片字幕
        self.video_path_var = tk.StringVar()
        self.video_output_dir_var = tk.StringVar(value=os.path.join(current_dir, "output"))
        self.whisper_model_var = tk.StringVar(value="base")
        self.whisper_asr_lang_var = tk.StringVar(value="中文")
        self.whisper_use_cuda_var = tk.BooleanVar(value=True)
        self.whisper_word_ts_var = tk.BooleanVar(value=False)
        self.video_segments: list[dict] = []
        self.video_translated_segments: list[dict] | None = None
        self.dual_subs_var = tk.BooleanVar(value=False)
        self.ktv_mode_var = tk.BooleanVar(value=False)
        # 預設 False：匯出／單字幕燒錄只用辨識結果，不必先翻譯（適合純中文口語辨識後直接燒錄）
        self.use_translated_for_export_var = tk.BooleanVar(value=False)
        self._cached_video_duration_sec: float | None = None
        self._video_progress_after_id: str | None = None
        self._transcribe_progress_active: bool = False
        # 長片辨識時節流 GUI 更新，避免每句 after(0) 塞爆 Tk 事件佇列導致視窗無預警關閉
        # 背景執行緒 → 主執行緒：Tk 只能在主執行緒更新，否則 Windows 上常整個程序閃退
        self._ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._ui_poll_after_id: str | None = None
        self._transcribe_segment_count: int = 0
        self._transcribe_preview_lines: list[str] = []
        self._whisper_proc: subprocess.Popen[str] | None = None
        self._whisper_status_path: str | None = None
        self._whisper_result_path: str | None = None
        self._whisper_expected_srt: str | None = None

        self.create_widgets()
        self.report_callback_exception = self._on_tk_callback_exception
        append_session_log("translation_tool 啟動")
        self.check_python_version()
        self.check_ffmpeg_startup()
        self.check_cuda_startup()
        self.check_whisper_cache_startup()

    def create_widgets(self):
        # --- 標題 ---
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(pady=(16, 8))
        ctk.CTkLabel(header, text="翻譯工具 · 人聲分離 · 影片字幕", font=("Roboto Medium", 22)).pack()
        ctk.CTkLabel(header, text="文字翻譯、Demucs 人聲/伴奏分離、影片語音轉字幕並燒錄", font=("Roboto", 12), text_color="gray").pack()

        # --- 分頁 ---
        self.tabview = ctk.CTkTabview(self, width=780)
        self.tabview.pack(fill="both", expand=True, padx=20, pady=8)

        self.tab_translate = self.tabview.add("文字翻譯")
        self.tab_separate = self.tabview.add("人聲/音樂分離")
        self.tab_video = self.tabview.add("影片字幕")

        self.build_translate_tab()
        self.build_separate_tab()
        self.build_video_subtitle_tab()

        # --- 日誌 ---
        self.textbox_log = ctk.CTkTextbox(self, height=100, font=("Consolas", 11), activate_scrollbars=True)
        self.textbox_log.pack(fill="x", padx=20, pady=(0, 16))
        self.log_message("就緒。可使用「文字翻譯」、「人聲/音樂分離」或「影片字幕」分頁。")

    def build_translate_tab(self):
        """建立「文字翻譯」分頁。"""
        f = self.tab_translate

        ctk.CTkLabel(f, text="來源文字", font=("Roboto", 12), text_color="gray").pack(anchor="w", padx=12, pady=(10, 2))
        self.entry_source_text = ctk.CTkTextbox(f, height=130, font=("Consolas", 12))
        self.entry_source_text.pack(fill="x", padx=12, pady=(0, 6))

        lang_row = ctk.CTkFrame(f, fg_color="transparent")
        lang_row.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(lang_row, text="從", font=("Roboto", 12)).pack(side="left", padx=(0, 6))
        self.combo_src_lang = ctk.CTkComboBox(lang_row, values=LANG_LIST, width=130)
        self.combo_src_lang.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(lang_row, text="→", font=("Roboto", 12)).pack(side="left", padx=(0, 10))
        self.combo_tgt_lang = ctk.CTkComboBox(lang_row, values=[x for x in LANG_LIST if x != "自動偵測"], width=130)
        self.combo_tgt_lang.pack(side="left", padx=(0, 16))
        if "zh-TW" in LANG_LIST:
            self.combo_tgt_lang.set("zh-TW")
        self.btn_translate = ctk.CTkButton(lang_row, text="翻譯", font=("Roboto Medium", 13), width=80, height=32, command=self.run_translate)
        self.btn_translate.pack(side="left")

        ctk.CTkLabel(f, text="翻譯結果", font=("Roboto", 12), text_color="gray").pack(anchor="w", padx=12, pady=(2, 2))
        self.entry_result_text = ctk.CTkTextbox(f, height=150, font=("Consolas", 12))
        self.entry_result_text.pack(fill="both", expand=True, padx=12, pady=(0, 12))

    def build_separate_tab(self):
        """建立「人聲/音樂分離」分頁。"""
        f = self.tab_separate
        main = ctk.CTkFrame(f, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=12, pady=12)

        ctk.CTkLabel(main, text="輸入檔案", font=("Roboto", 12), text_color="gray").grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.entry_input = ctk.CTkEntry(main, textvariable=self.input_path_var, width=480, placeholder_text="MP4 / MP3 / WAV / MKV / FLAC …")
        self.entry_input.grid(row=1, column=0, sticky="ew", padx=(0, 10), pady=(0, 10))
        ctk.CTkButton(main, text="瀏覽", width=90, command=self.browse_file).grid(row=1, column=1, pady=(0, 10))

        ctk.CTkLabel(main, text="輸出資料夾", font=("Roboto", 12), text_color="gray").grid(row=2, column=0, sticky="w", pady=(0, 2))
        self.entry_output = ctk.CTkEntry(main, textvariable=self.output_path_var, width=480)
        self.entry_output.grid(row=3, column=0, sticky="ew", padx=(0, 10), pady=(0, 10))
        ctk.CTkButton(main, text="變更", width=90, fg_color="#555", hover_color="#333", command=self.browse_output_folder).grid(row=3, column=1, pady=(0, 10))

        model_row = ctk.CTkFrame(main, fg_color="transparent")
        model_row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ctk.CTkLabel(model_row, text="分離模型:", font=("Roboto", 12)).pack(side="left", padx=(0, 8))
        self.combo_demucs = ctk.CTkComboBox(model_row, variable=self.demucs_model_var, values=["htdemucs_ft", "htdemucs", "mdx_extra"], width=160)
        self.combo_demucs.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(model_row, text="htdemucs_ft 品質最佳（推薦）", text_color="gray", font=("Roboto", 11)).pack(side="left")

        self.btn_run = ctk.CTkButton(
            main, text="開始分離", font=("Roboto Medium", 14), height=40, fg_color="#1f538d", hover_color="#14375e",
            command=self.start_separate_thread
        )
        self.btn_run.grid(row=5, column=0, columnspan=2, pady=(20, 10), sticky="w")

        self.progressbar = ctk.CTkProgressBar(main, mode="indeterminate", width=520)
        self.progressbar.grid(row=6, column=0, columnspan=2, sticky="ew", pady=6)
        self.progressbar.set(0)
        main.columnconfigure(0, weight=1)

    def build_video_subtitle_tab(self) -> None:
        """建立「影片字幕」分頁。"""
        f = self.tab_video
        main = ctk.CTkFrame(f, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=12, pady=10)

        row = 0
        # ── 影片選擇 ──
        ctk.CTkLabel(main, text="影片", font=("Roboto", 12), text_color="gray").grid(row=row, column=0, sticky="w", pady=(0, 2))
        row += 1
        self.entry_video = ctk.CTkEntry(main, textvariable=self.video_path_var, width=520, placeholder_text="選擇影片檔…")
        self.entry_video.grid(row=row, column=0, sticky="ew", padx=(0, 8), pady=(0, 4))
        ctk.CTkButton(main, text="瀏覽", width=90, command=self.browse_video).grid(row=row, column=1, pady=(0, 4))
        row += 1
        video_info_row = ctk.CTkFrame(main, fg_color="transparent")
        video_info_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.label_video_duration = ctk.CTkLabel(video_info_row, text="時長：—", font=("Roboto", 11), text_color="gray")
        self.label_video_duration.pack(side="left", padx=(0, 16))
        ctk.CTkLabel(video_info_row, text="已有 SRT？", font=("Roboto", 11), text_color="gray").pack(side="left", padx=(0, 6))
        self.btn_load_srt = ctk.CTkButton(video_info_row, text="載入 SRT", width=90, height=26, fg_color="#555", hover_color="#333", font=("Roboto", 11), command=self.load_external_srt)
        self.btn_load_srt.pack(side="left")
        row += 1

        # ── 輸出目錄 ──
        ctk.CTkLabel(main, text="輸出目錄", font=("Roboto", 12), text_color="gray").grid(row=row, column=0, sticky="w", pady=(0, 2))
        row += 1
        self.entry_video_out = ctk.CTkEntry(main, textvariable=self.video_output_dir_var, width=520)
        self.entry_video_out.grid(row=row, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))
        ctk.CTkButton(main, text="變更", width=90, fg_color="#555", command=self.browse_video_output).grid(row=row, column=1, pady=(0, 8))
        row += 1

        # ── Whisper 設定（模型 + 語言 + CUDA 同一行）──
        ctk.CTkLabel(main, text="Whisper 辨識設定", font=("Roboto", 12), text_color="gray").grid(row=row, column=0, sticky="w", pady=(0, 2))
        row += 1
        whisper_row = ctk.CTkFrame(main, fg_color="transparent")
        whisper_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ctk.CTkLabel(whisper_row, text="模型:", font=("Roboto", 12)).pack(side="left", padx=(0, 4))
        self.combo_whisper = ctk.CTkComboBox(whisper_row, variable=self.whisper_model_var, values=["tiny", "base", "small", "medium", "large-v2", "large-v3"], width=108)
        self.combo_whisper.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(whisper_row, text="語言:", font=("Roboto", 12)).pack(side="left", padx=(0, 4))
        self.combo_whisper_lang = ctk.CTkComboBox(whisper_row, variable=self.whisper_asr_lang_var, values=WHISPER_ASR_LANG_LABELS, width=100)
        self.combo_whisper_lang.pack(side="left", padx=(0, 16))
        self.check_whisper_cuda = ctk.CTkCheckBox(whisper_row, text="GPU 加速 (CUDA)", variable=self.whisper_use_cuda_var, font=("Roboto", 12))
        self.check_whisper_cuda.pack(side="left")
        row += 1

        whisper_opts_row = ctk.CTkFrame(main, fg_color="transparent")
        whisper_opts_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.check_whisper_word_ts = ctk.CTkCheckBox(
            whisper_opts_row,
            text="逐字時間軸（KTV 需要；長片 + large 模型若取消可快非常多）",
            variable=self.whisper_word_ts_var,
            font=("Roboto", 11),
        )
        self.check_whisper_word_ts.pack(side="left")
        row += 1

        # ── 操作按鈕 ──
        btn_row = ctk.CTkFrame(main, fg_color="transparent")
        btn_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.btn_transcribe = ctk.CTkButton(btn_row, text="開始辨識", font=("Roboto Medium", 13), width=100, command=self.start_transcribe_thread)
        self.btn_transcribe.pack(side="left", padx=(0, 8))
        self.btn_export_srt = ctk.CTkButton(btn_row, text="匯出 SRT", font=("Roboto", 12), fg_color="#555", width=90, state="disabled", command=self.export_srt)
        self.btn_export_srt.pack(side="left", padx=(0, 8))
        self.btn_burn = ctk.CTkButton(btn_row, text="燒錄字幕", font=("Roboto", 12), fg_color="#1f538d", width=90, state="disabled", command=self.start_burn_thread)
        self.btn_burn.pack(side="left")
        row += 1

        # ── 進度 ──
        self.label_video_job_status = ctk.CTkLabel(main, text="", font=("Roboto", 11), text_color="gray")
        self.label_video_job_status.grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 2))
        row += 1
        self.progress_video = ctk.CTkProgressBar(main, mode="determinate", width=560)
        self.progress_video.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.progress_video.set(0)
        row += 1

        # ── 選項（2欄排列）──
        chk_frame = ctk.CTkFrame(main, fg_color="transparent")
        chk_frame.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.check_dual_subs = ctk.CTkCheckBox(chk_frame, text="雙字幕（原文＋譯文；須先翻譯）", variable=self.dual_subs_var, font=("Roboto", 12))
        self.check_dual_subs.grid(row=0, column=0, sticky="w", padx=(0, 20))
        self.check_ktv_mode = ctk.CTkCheckBox(
            chk_frame,
            text="KTV 逐字高亮（需逐字時間軸）",
            variable=self.ktv_mode_var,
            font=("Roboto", 12),
            command=self._on_ktv_mode_toggle,
        )
        self.check_ktv_mode.grid(row=0, column=1, sticky="w")
        self.check_use_translated_export = ctk.CTkCheckBox(chk_frame, text="匯出 / 燒錄時使用翻譯後字幕（預設：直接用辨識結果）", variable=self.use_translated_for_export_var, font=("Roboto", 12))
        self.check_use_translated_export.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        row += 1

        # ── 字幕預覽 ──
        ctk.CTkLabel(main, text="字幕預覽（可直接編輯後再匯出 / 燒錄）", font=("Roboto", 12), text_color="gray").grid(row=row, column=0, sticky="w", pady=(2, 2))
        row += 1
        self.textbox_segments = ctk.CTkTextbox(main, height=155, font=("Consolas", 11))
        self.textbox_segments.grid(row=row, column=0, columnspan=2, sticky="nsew", pady=(0, 6))
        row += 1

        # ── 翻譯字幕 ──
        trans_row = ctk.CTkFrame(main, fg_color="transparent")
        trans_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ctk.CTkLabel(trans_row, text="翻譯至:", font=("Roboto", 12)).pack(side="left", padx=(0, 6))
        self.combo_video_tgt_lang = ctk.CTkComboBox(trans_row, values=[x for x in LANG_LIST if x != "自動偵測"], width=90)
        self.combo_video_tgt_lang.set("zh-TW")
        self.combo_video_tgt_lang.pack(side="left", padx=(0, 10))
        self.btn_translate_segments = ctk.CTkButton(trans_row, text="翻譯全部字幕", font=("Roboto", 12), state="disabled", command=self.start_translate_segments_thread)
        self.btn_translate_segments.pack(side="left")

        main.columnconfigure(0, weight=1)
        main.rowconfigure(row - 1, weight=1)

    def log_message(self, message: str) -> None:
        """在日誌區追加一行訊息。"""
        self.textbox_log.configure(state="normal")
        self.textbox_log.insert("end", f">> {message}\n")
        self.textbox_log.see("end")
        self.textbox_log.configure(state="disabled")

    def _on_tk_callback_exception(self, exc_type, exc_value, exc_tb) -> None:
        """Tk after() 回調若拋錯，記錄並提示，避免長片辨識後視窗靜默消失。"""
        tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        print(f"[GUI 錯誤]\n{tb}", flush=True)
        self.log_message(f"介面錯誤: {exc_value}")
        try:
            messagebox.showerror("程式錯誤", f"介面更新時發生錯誤（視窗不會自動關閉）：\n{exc_value}")
        except Exception:
            pass

    def _ui_post(self, kind: str, payload: object = None) -> None:
        """背景執行緒安全：只放入佇列，由主執行緒 _poll_ui_queue 處理。"""
        self._ui_queue.put((kind, payload))

    def _start_ui_poll(self) -> None:
        """啟動主執行緒輪詢（辨識開始時呼叫）。"""
        if self._ui_poll_after_id is None:
            self._poll_ui_queue()

    def _stop_ui_poll(self) -> None:
        """停止輪詢並清空佇列。"""
        aid = self._ui_poll_after_id
        self._ui_poll_after_id = None
        if aid is not None:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
        while True:
            try:
                self._ui_queue.get_nowait()
            except queue.Empty:
                break

    def _poll_ui_queue(self) -> None:
        """主執行緒專用：消化背景執行緒送來的 UI 事件。"""
        self._ui_poll_after_id = None
        processed = 0
        while processed < 80:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                if kind == "log":
                    self.log_message(str(payload))
                elif kind == "status":
                    self.label_video_job_status.configure(text=str(payload))
                elif kind == "progress":
                    frac, end_sec, dur, seg_n = payload  # type: ignore[misc]
                    self._transcribe_segment_count = int(seg_n)
                    if self.progress_video.cget("mode") == "determinate":
                        self.progress_video.set(float(frac))
                        pct = int(float(frac) * 100)
                        self.label_video_job_status.configure(
                            text=(
                                f"辨識中… 影音進度 {format_hms_duration(float(end_sec))} / "
                                f"{format_hms_duration(float(dur))}（{pct}%）· 已 {seg_n} 段"
                            ),
                        )
                elif kind == "segment_line":
                    line = str(payload)
                    self._transcribe_segment_count += 1
                    self._transcribe_preview_lines.append(line)
                    if len(self._transcribe_preview_lines) > SEGMENT_PREVIEW_MAX_LINES:
                        self._transcribe_preview_lines = self._transcribe_preview_lines[-SEGMENT_PREVIEW_MAX_LINES:]
                    self.textbox_segments.configure(state="normal")
                    self.textbox_segments.delete("1.0", "end")
                    header = (
                        f"（即時預覽最近 {len(self._transcribe_preview_lines)} 段，"
                        f"共已辨識約 {self._transcribe_segment_count} 段；完整內容見 SRT 檔）\n\n"
                    )
                    self.textbox_segments.insert("1.0", header + "\n".join(self._transcribe_preview_lines))
                    self.textbox_segments.see("end")
                elif kind == "clear_segments":
                    self._transcribe_segment_count = 0
                    self._transcribe_preview_lines = []
                    self.textbox_segments.configure(state="normal")
                    self.textbox_segments.delete("1.0", "end")
                elif kind == "transcribe_done":
                    self._handle_transcribe_done(payload)
            except Exception as e:
                print(f"[UI 佇列錯誤] {kind}: {e}", flush=True)
                traceback.print_exc()
        if self._whisper_proc is not None:
            try:
                self._poll_whisper_status_from_main()
            except Exception as e:
                print(f"[狀態輪詢錯誤] {e}", flush=True)
        self._ui_poll_after_id = self.after(120, self._poll_ui_queue)

    @staticmethod
    def _auto_save_srt_worker(segments: list[dict], video_path: str, out_dir: str) -> tuple[str | None, str | None]:
        """
        背景執行緒寫入 SRT（不碰 Tk）。
        回傳 (成功路徑, 錯誤訊息)。
        """
        if not segments:
            return None, None
        target_dir = (out_dir or "").strip() or os.path.join(current_dir, "output")
        base = os.path.splitext(os.path.basename(video_path))[0] if video_path else "subtitle"
        srt_path = os.path.join(target_dir, f"{base}.srt")
        try:
            save_segments_srt(segments, srt_path)
            return srt_path, None
        except OSError as e:
            return None, str(e)

    @staticmethod
    def _strip_word_timestamps_if_unused(segments: list[dict], keep_words: bool) -> list[dict]:
        """非 KTV 模式可丟棄逐字時間軸，降低長片記憶體與 GUI 負擔。"""
        if keep_words:
            return segments
        return [{k: v for k, v in seg.items() if k != "words"} for seg in segments]

    def check_python_version(self) -> None:
        """若為 Python 3.14+ 則提示建議使用 3.11/3.12。"""
        ver = sys.version_info
        if ver >= (3, 14):
            self.log_message("注意：你正在使用 Python 3.14+，若遇問題建議改用 Python 3.11 或 3.12。")

    def check_ffmpeg_startup(self) -> None:
        """啟動時檢查 ffmpeg 是否存在。"""
        if _ffmpeg_dir:
            self.log_message(f"已偵測到 FFmpeg：{_ffmpeg_dir}")
        else:
            self.log_message("警告：找不到 ffmpeg.exe。請下載 Windows 版並將 ffmpeg.exe 放在程式同目錄。")

    def check_cuda_startup(self) -> None:
        """啟動時檢查 CUDA GPU；不可用時自動關閉 GPU 選項並提示。"""
        info = _get_cuda_info()
        if info:
            self.log_message(f"GPU 可用：{info}（已啟用 CUDA 加速）。")
        else:
            self.log_message("未偵測到 CUDA GPU（需 NVIDIA 顯卡 + CUDA 版 PyTorch）。")
            if self.whisper_use_cuda_var.get():
                self.whisper_use_cuda_var.set(False)
                self.log_message("已自動關閉 CUDA 選項，改用 CPU。若要啟用 GPU 請執行：pip install torch --index-url https://download.pytorch.org/whl/cu121")

    def check_whisper_cache_startup(self) -> None:
        """啟動時顯示 Whisper / HF Hub 模型快取路徑（large-v2 等下載後會留在這裡）。"""
        try:
            root = whisper_hub_cache_dir()
            self.log_message(f"Whisper 模型快取：{root}")
            try:
                import ctranslate2

                self.log_message(f"ctranslate2 版本：{ctranslate2.__version__}（GPU 由此套件驅動）")
            except Exception:
                pass
            if whisper_local_files_only_from_env():
                self.log_message("已設定 WHISPER_LOCAL_ONLY：僅使用本機模型，不會向網路下載。")
        except Exception:
            pass

    def browse_file(self) -> None:
        """選擇要分離的媒體檔。"""
        filetypes = (
            ("媒體檔", "*.mp4 *.mp3 *.wav *.mkv *.flac *.mov"),
            ("All files", "*.*"),
        )
        path = filedialog.askopenfilename(title="選擇檔案", filetypes=filetypes)
        if path:
            self.input_path_var.set(path)
            self.log_message(f"已選檔案: {os.path.basename(path)}")

    def browse_output_folder(self) -> None:
        """選擇輸出資料夾。"""
        folder = filedialog.askdirectory(title="選擇輸出資料夾")
        if folder:
            self.output_path_var.set(folder)

    def browse_video(self) -> None:
        """選擇影片檔。"""
        path = filedialog.askopenfilename(
            title="選擇影片",
            filetypes=(("影片", "*.mp4 *.mkv *.avi *.mov *.webm"), ("All", "*.*")),
        )
        if path:
            self.video_path_var.set(path)
            self.log_message(f"已選影片: {os.path.basename(path)}")
            self._refresh_video_duration_label(path)

    def _on_ktv_mode_toggle(self) -> None:
        """勾選 KTV 時自動開啟逐字時間軸（燒錄 KTV 前須重新辨識）。"""
        if self.ktv_mode_var.get():
            self.whisper_word_ts_var.set(True)

    def _refresh_video_duration_label(self, path: str | None = None) -> None:
        """以 ffprobe 更新影片長度顯示與內部快取（秒）。"""
        p = (path or self.video_path_var.get() or "").strip()
        if not p or not os.path.isfile(p):
            self._cached_video_duration_sec = None
            self.label_video_duration.configure(text="時長：—")
            return
        d = get_media_duration_seconds(p)
        self._cached_video_duration_sec = d
        if d is None:
            self.label_video_duration.configure(text="時長：無法取得")
        else:
            self.label_video_duration.configure(text=f"時長：{format_hms_duration(d)}（{format_minutes_detail(d)}）")

    def _cancel_video_progress_timer(self) -> None:
        """取消辨識用週期性 after 計時。"""
        aid = getattr(self, "_video_progress_after_id", None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
            self._video_progress_after_id = None

    def _start_transcribe_progress_tracking(self, duration_sec: float | None) -> None:
        """
        Whisper 辨識期間以經過時間與片長、模型粗略估計進度（官方 API 無細部回調）。
        """
        self._cancel_video_progress_timer()
        self._transcribe_progress_active = True
        self._transcribe_started_monotonic = time.monotonic()
        self._transcribe_duration_sec = duration_sec
        model = self.whisper_model_var.get()
        use_cuda = self.whisper_use_cuda_var.get()
        ratio_dict = WHISPER_GPU_PROCESSING_RATIO if use_cuda else WHISPER_EST_PROCESSING_RATIO
        ratio = ratio_dict.get(model, 1.0)
        if duration_sec:
            self._transcribe_est_total_sec = 25.0 + max(10.0, float(duration_sec) * ratio)
        else:
            self._transcribe_est_total_sec = max(120.0, 90.0 * ratio)
        self.progress_video.configure(mode="determinate")
        self.progress_video.set(0)
        self._transcribe_tick()

    def _transcribe_tick(self) -> None:
        """週期更新辨識進度文字與進度條。"""
        if not getattr(self, "_transcribe_progress_active", False):
            return
        elapsed = time.monotonic() - float(getattr(self, "_transcribe_started_monotonic", time.monotonic()))
        est = max(30.0, float(getattr(self, "_transcribe_est_total_sec", 120.0)))
        frac = min(0.97, elapsed / est)
        dur = getattr(self, "_transcribe_duration_sec", None)
        pct = int(frac * 100)

        # 超過估計時間後切換成不定進度動畫，讓使用者知道仍在運作
        if frac >= 0.97:
            if self.progress_video.cget("mode") != "indeterminate":
                self.progress_video.configure(mode="indeterminate")
                self.progress_video.start()
            if isinstance(dur, (int, float)) and dur > 0:
                status = (
                    f"模型仍在辨識中，請耐心等候… 已耗時 {format_hms_duration(elapsed)} · "
                    f"片長 {format_hms_duration(float(dur))}（{format_minutes_detail(float(dur))}）"
                )
            else:
                status = f"模型仍在辨識中，請耐心等候… 已耗時 {format_hms_duration(elapsed)}"
        else:
            self.progress_video.set(frac)
            if isinstance(dur, (int, float)) and dur > 0:
                status = (
                    f"辨識中… 已耗時 {format_hms_duration(elapsed)} · 片長 {format_hms_duration(float(dur))} "
                    f"（{format_minutes_detail(float(dur))}）· 估計進度約 {pct}%（僅供參考）"
                )
            else:
                status = (
                    f"辨識中… 已耗時 {format_hms_duration(elapsed)} · 估計進度約 {pct}% "
                    f"（未取得片長，為粗略估計）"
                )

        self.label_video_job_status.configure(text=status)
        # CMD 進度改由 run_transcribe 的心跳與 faster-whisper tqdm 輸出；此處只用 \r 會蓋掉逐句字幕。
        self._video_progress_after_id = self.after(400, self._transcribe_tick)

    def _on_burn_progress_ui(self, current_sec: float, total_sec: float | None) -> None:
        """更新燒錄進度（須於主執行緒呼叫）。"""
        if total_sec is not None and float(total_sec) > 0:
            t = float(total_sec)
            c = max(0.0, float(current_sec))
            frac = min(1.0, max(0.0, c / t))
            self.progress_video.set(frac)
            pct = int(frac * 100)
            self.label_video_job_status.configure(
                text=(
                    f"燒錄中… 已處理影音約 {format_hms_duration(c)} / {format_hms_duration(t)} "
                    f"（{pct}% · 片長 {format_minutes_detail(t)}）"
                ),
            )
        else:
            c = max(0.0, float(current_sec))
            self.label_video_job_status.configure(
                text=f"燒錄中… ffmpeg 已處理至約 {format_hms_duration(c)}（未取得總長）",
            )

    def _on_translate_segment_progress_ui(self, done: int, total: int) -> None:
        """更新字幕句級翻譯進度。"""
        if total <= 0:
            return
        frac = min(1.0, max(0.0, done / total))
        self.progress_video.set(frac)
        self.label_video_job_status.configure(
            text=f"翻譯中… {done} / {total} 句（{int(frac * 100)}%）",
        )

    def browse_video_output(self) -> None:
        """選擇影片/字幕輸出目錄。"""
        folder = filedialog.askdirectory(title="選擇輸出目錄")
        if folder:
            self.video_output_dir_var.set(folder)

    def _fill_textbox_from_segments(self, segments: list[dict]) -> None:
        """依 segments 填入下方字幕預覽（與辨識完成後格式相同）。"""
        lines: list[str] = []
        for s in segments:
            t0, t1 = s.get("start", 0), s.get("end", 0)
            text = (s.get("text") or "").strip()
            if text:
                lines.append(f"[{_sec_to_srt_time(t0)} --> {_sec_to_srt_time(t1)}] {text}")
        self.textbox_segments.delete("1.0", "end")
        self.textbox_segments.insert("1.0", "\n".join(lines))

    def load_external_srt(self) -> None:
        """從檔案載入既有 SRT，可接著匯出或燒錄（不需先跑 Whisper）。"""
        path = filedialog.askopenfilename(
            title="選擇 SRT 字幕檔",
            filetypes=(("SRT 字幕", "*.srt"), ("所有檔案", "*.*")),
        )
        if not path:
            return
        try:
            segments = read_srt_file_as_segments(path)
        except OSError as e:
            messagebox.showerror("載入失敗", f"無法讀取檔案：\n{e}")
            return
        except (ValueError, UnicodeDecodeError) as e:
            messagebox.showerror("載入失敗", f"SRT 解析失敗：\n{e}")
            return
        if not segments:
            messagebox.showwarning("提示", "檔案內沒有有效的字幕段落，請確認為標準 SRT（含時間軸與文字）。")
            return
        self.video_segments = segments
        self.video_translated_segments = None
        self._fill_textbox_from_segments(segments)
        self.btn_export_srt.configure(state="normal")
        self.btn_burn.configure(state="normal")
        self.btn_translate_segments.configure(state="normal")
        self.log_message(f"已載入 SRT：{os.path.basename(path)}（{len(segments)} 段），可匯出或燒錄進影片。")

    def run_translate(self) -> None:
        """在背景執行翻譯，避免卡住視窗。"""
        src = self.entry_source_text.get("1.0", "end")
        if not src.strip():
            messagebox.showwarning("提示", "請輸入要翻譯的文字。")
            return
        self.entry_result_text.delete("1.0", "end")
        self.btn_translate.configure(state="disabled", text="翻譯中...")
        self.log_message("開始翻譯...")

        def do_translate():
            try:
                result = translate_text(
                    src,
                    self.combo_src_lang.get(),
                    self.combo_tgt_lang.get(),
                )
                self.after(0, lambda: self._apply_translate_result(result, None))
            except Exception as e:
                self.after(0, lambda m=str(e): self._apply_translate_result("", m))

        threading.Thread(target=do_translate, daemon=True).start()

    def _apply_translate_result(self, result: str, error: str | None) -> None:
        """在主線程更新翻譯結果與按鈕狀態。"""
        self.btn_translate.configure(state="normal", text="翻譯")
        if error:
            self.log_message(f"翻譯錯誤: {error}")
            messagebox.showerror("翻譯錯誤", error)
            return
        self.entry_result_text.delete("1.0", "end")
        self.entry_result_text.insert("1.0", result)
        self.log_message("翻譯完成。")

    def start_separate_thread(self) -> None:
        """啟動人聲/音樂分離（另開執行緒）。"""
        input_file = self.input_path_var.get().strip()
        if not input_file:
            messagebox.showwarning("提示", "請先選擇要處理的檔案。")
            return
        if not os.path.isfile(input_file):
            messagebox.showerror("錯誤", "找不到檔案。")
            return
        self.btn_run.configure(state="disabled", text="處理中...")
        self.progressbar.set(0)
        self.progressbar.start()
        thread = threading.Thread(target=self.run_separate, args=(input_file,), daemon=True)
        thread.start()

    def run_separate(self, input_file: str) -> None:
        """執行 Demucs 人聲/伴奏分離。"""
        try:
            output_dir = self.output_path_var.get()
            model = self.demucs_model_var.get()
            self.log_message("-" * 30)
            self.log_message(f"開始分離: {os.path.basename(input_file)}（模型: {model}）")
            self.log_message(f"輸出: {output_dir}")

            run_demucs_separation(input_file, output_dir, model=model)

            self.log_message("分離完成。")
            self.log_message(f"輸出目錄: {output_dir}（內有 vocals.wav、drums.wav 等）")
            self.after(0, lambda: messagebox.showinfo("完成", "人聲/音樂分離完成。"))
        except FileNotFoundError:
            self.log_message("找不到 demucs，請安裝: pip install demucs")
            self.after(0, lambda: messagebox.showerror("錯誤", "未安裝 Demucs，請執行: pip install demucs"))
        except subprocess.CalledProcessError as e:
            self.log_message(f"Demucs 執行錯誤: {e}")
            self.after(0, lambda: messagebox.showerror("錯誤", f"分離失敗: {e}"))
        except Exception as e:
            err = str(e)
            self.log_message(f"錯誤: {err}")
            self.after(0, lambda: messagebox.showerror("錯誤", f"處理失敗: {err}"))
        finally:
            self.after(0, self.reset_separate_ui)

    def reset_separate_ui(self) -> None:
        """分離完成後恢復按鈕與進度條。"""
        self.progressbar.stop()
        self.progressbar.set(0)
        self.btn_run.configure(state="normal", text="開始分離")

    # ---------- 影片字幕 ----------
    def start_transcribe_thread(self) -> None:
        """背景執行語音轉文字。"""
        video_path = self.video_path_var.get().strip()
        if not video_path or not os.path.isfile(video_path):
            messagebox.showwarning("提示", "請先選擇影片檔。")
            return
        self.btn_transcribe.configure(state="disabled", text="辨識中...")
        self.btn_export_srt.configure(state="disabled")
        self.btn_burn.configure(state="disabled")
        self.btn_translate_segments.configure(state="disabled")
        self._transcribe_segment_count = 0
        self._transcribe_preview_lines = []
        self._start_ui_poll()
        self._ui_post("clear_segments")
        self._refresh_video_duration_label(video_path)
        self.progress_video.configure(mode="determinate")
        self.progress_video.set(0)
        self.label_video_job_status.configure(text="正在啟動辨識子程序…")
        out_dir = (self.video_output_dir_var.get() or "").strip() or os.path.join(current_dir, "output")
        keep_words = self.ktv_mode_var.get()
        transcribe_cfg = {
            "model_size": self.whisper_model_var.get(),
            "lang_code": WHISPER_ASR_LANG_LABEL_TO_CODE.get(self.whisper_asr_lang_var.get()),
            "lang_label": self.whisper_asr_lang_var.get(),
            "use_cuda": self.whisper_use_cuda_var.get(),
            "use_word_ts": self.whisper_word_ts_var.get(),
            "clip_dur": self._cached_video_duration_sec,
        }
        threading.Thread(
            target=self.run_transcribe,
            args=(video_path, out_dir, keep_words, transcribe_cfg),
            daemon=True,
        ).start()

    def run_transcribe(
        self,
        video_path: str,
        out_dir: str,
        keep_words: bool,
        transcribe_cfg: dict,
    ) -> None:
        """啟動獨立子程序做 Whisper 辨識（CUDA 崩潰不會關閉 GUI）。"""
        job_id = f"{os.getpid()}_{int(time.time() * 1000)}"
        temp_dir = tempfile.gettempdir()
        status_path = os.path.join(temp_dir, f"fw_status_{job_id}.json")
        result_path = os.path.join(temp_dir, f"fw_result_{job_id}.json")
        base = os.path.splitext(os.path.basename(video_path))[0]
        expected_srt = os.path.join(out_dir, f"{base}.srt")
        self._whisper_status_path = status_path
        self._whisper_result_path = result_path
        self._whisper_expected_srt = expected_srt

        worker_script = os.path.join(current_dir, "whisper_transcribe_worker.py")
        if not os.path.isfile(worker_script):
            self._ui_post(
                "transcribe_done",
                {
                    "segments": [],
                    "auto_srt": None,
                    "save_err": "找不到 whisper_transcribe_worker.py",
                    "error": "找不到 whisper_transcribe_worker.py",
                    "total_seen": 0,
                },
            )
            return

        lang_code = transcribe_cfg.get("lang_code")
        cmd = [
            sys.executable,
            worker_script,
            "--video",
            video_path,
            "--out-dir",
            out_dir,
            "--model",
            str(transcribe_cfg.get("model_size") or "base"),
            "--status-file",
            status_path,
            "--result-file",
            result_path,
        ]
        if lang_code:
            cmd.extend(["--lang", str(lang_code)])
        clip_dur = transcribe_cfg.get("clip_dur")
        if isinstance(clip_dur, (int, float)) and clip_dur > 0:
            cmd.extend(["--duration", str(float(clip_dur))])
        if transcribe_cfg.get("use_cuda"):
            cmd.append("--cuda")
        if transcribe_cfg.get("use_word_ts"):
            cmd.append("--word-ts")
        if keep_words:
            cmd.append("--keep-words")

        self._ui_post("log", "已啟動獨立辨識程序（與視窗分離；即使 CUDA 異常也不會關閉 GUI）")
        print(f"[辨識] 子程序: {' '.join(cmd)}", flush=True)

        popen_kw: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        popen_kw["env"] = child_env
        if sys.platform == "win32":
            popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            proc = subprocess.Popen(cmd, **popen_kw)
        except OSError as e:
            self._ui_post(
                "transcribe_done",
                {
                    "segments": [],
                    "auto_srt": None,
                    "save_err": str(e),
                    "error": f"無法啟動辨識子程序: {e}",
                    "total_seen": 0,
                },
            )
            return

        self._whisper_proc = proc
        threading.Thread(target=self._watch_whisper_subprocess, args=(proc, result_path, expected_srt), daemon=True).start()
        threading.Thread(target=self._drain_whisper_stdout, args=(proc,), daemon=True).start()

    def _drain_whisper_stdout(self, proc: subprocess.Popen[str]) -> None:
        """轉印子程序 stdout 到終端機。"""
        try:
            if proc.stdout:
                for line in proc.stdout:
                    print(line.rstrip(), flush=True)
        except Exception:
            pass

    def _read_whisper_status_file(self) -> dict | None:
        path = self._whisper_status_path
        if not path or not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    def _poll_whisper_status_from_main(self) -> None:
        """主執行緒輪詢子程序狀態檔（由 _poll_ui_queue 末尾觸發）。"""
        if self._whisper_proc is None:
            return
        st = self._read_whisper_status_file()
        if not st:
            return
        dur = float(st.get("duration") or 0.0)
        last_end = float(st.get("last_end") or 0.0)
        seg_n = int(st.get("segment_count") or 0)
        phase = str(st.get("phase") or "")
        if dur > 0 and last_end > 0 and self.progress_video.cget("mode") == "determinate":
            frac = min(0.99, last_end / dur)
            self.progress_video.set(frac)
            pct = int(frac * 100)
            self.label_video_job_status.configure(
                text=(
                    f"子程序辨識中（{phase}）… {format_hms_duration(last_end)} / "
                    f"{format_hms_duration(dur)}（{pct}%）· 已 {seg_n} 段"
                ),
            )
        elif phase:
            self.label_video_job_status.configure(text=f"子程序辨識中… {phase} · 已 {seg_n} 段")

    def _watch_whisper_subprocess(
        self,
        proc: subprocess.Popen[str],
        result_path: str,
        expected_srt: str,
    ) -> None:
        """等待子程序結束並回報結果（背景執行緒，只透過佇列更新 UI）。"""
        exit_code = 1
        try:
            exit_code = proc.wait()
        except Exception as e:
            self._ui_post(
                "transcribe_done",
                {
                    "segments": [],
                    "auto_srt": None,
                    "save_err": str(e),
                    "error": str(e),
                    "total_seen": 0,
                },
            )
            return
        finally:
            self._whisper_proc = None

        result: dict = {}
        if os.path.isfile(result_path):
            try:
                with open(result_path, encoding="utf-8") as f:
                    result = json.load(f)
            except (OSError, json.JSONDecodeError):
                result = {}

        auto_srt = result.get("srt_path") or (expected_srt if os.path.isfile(expected_srt) else None)
        segments: list[dict] = []
        segments_file = result.get("segments_file")
        if segments_file and os.path.isfile(segments_file):
            try:
                with open(segments_file, encoding="utf-8") as f:
                    segments = json.load(f)
            except (OSError, json.JSONDecodeError):
                segments = []
        elif auto_srt and os.path.isfile(auto_srt):
            try:
                segments = read_srt_file_as_segments(auto_srt)
            except (OSError, ValueError):
                segments = []

        ok = bool(result.get("ok")) and exit_code == 0
        err = result.get("error")
        if not ok and not err:
            err = f"辨識子程序結束 code={exit_code}"
        if auto_srt and os.path.isfile(auto_srt):
            ok = True
            err = None

        seg_count = int(result.get("segment_count") or len(segments))
        print(f"[辨識] 子程序結束 code={exit_code} segments={seg_count} srt={auto_srt}", flush=True)
        append_session_log(
            f"子程序結束 code={exit_code} segments={seg_count} srt={auto_srt} err={err}",
        )

        self._ui_post(
            "transcribe_done",
            {
                "segments": segments,
                "auto_srt": auto_srt,
                "save_err": None if auto_srt else "未產生 SRT",
                "error": None if ok else str(err),
                "total_seen": seg_count,
            },
        )

    def _handle_transcribe_done(self, payload: object) -> None:
        """主執行緒：辨識結束後更新狀態（由 UI 佇列呼叫）。"""
        data = payload if isinstance(payload, dict) else {}
        segments = data.get("segments") or []
        auto_srt = data.get("auto_srt")
        save_err = data.get("save_err")
        error = data.get("error")
        total_seen = int(data.get("total_seen") or len(segments))

        self.video_segments = list(segments)
        self.video_translated_segments = None
        self._transcribe_segment_count = total_seen
        self._apply_transcribe_result(None, error, auto_srt, save_err)

    def _apply_transcribe_result(
        self,
        text_content: str | None,
        error: str | None,
        auto_srt_path: str | None = None,
        save_err: str | None = None,
    ) -> None:
        """更新字幕文字框與按鈕狀態。"""
        self._transcribe_progress_active = False
        self._cancel_video_progress_timer()
        self._stop_ui_poll()
        self.btn_transcribe.configure(state="normal", text="開始辨識")
        try:
            self.progress_video.stop()
        except Exception:
            pass
        self.progress_video.configure(mode="determinate")
        print("", flush=True)
        if error:
            self.progress_video.set(0)
            self.label_video_job_status.configure(text="")
            self.log_message(f"辨識錯誤: {error}")
            messagebox.showerror("錯誤", error)
            return
        self.progress_video.set(1.0)
        if text_content is not None:
            self.textbox_segments.delete("1.0", "end")
            self.textbox_segments.insert("1.0", text_content)
        elif self.video_segments and not self._transcribe_preview_lines:
            preview = self.video_segments[:SEGMENT_PREVIEW_MAX_LINES]
            note = (
                f"（共 {len(self.video_segments)} 段，以下僅預覽前 {len(preview)} 段；"
                "完整內容請開啟 SRT 檔）\n\n"
            )
            self.textbox_segments.delete("1.0", "end")
            self.textbox_segments.insert("1.0", note + segments_to_srt(preview))
        if self.video_segments:
            self.btn_export_srt.configure(state="normal")
            self.btn_burn.configure(state="normal")
            self.btn_translate_segments.configure(state="normal")
            n = len(self.video_segments)
            if auto_srt_path:
                self.label_video_job_status.configure(text=f"✓ 辨識完成 · SRT 已儲存")
                self.log_message(f"語音辨識完成，共 {n} 段字幕。SRT：{auto_srt_path}")
            else:
                extra = f" 存檔失敗：{save_err}" if save_err else ""
                self.label_video_job_status.configure(text=f"辨識完成 · 共 {n} 段（請按「匯出 SRT」）")
                self.log_message(f"語音辨識完成，共 {n} 段字幕。{extra}")
        else:
            self.progress_video.set(0)
            self.label_video_job_status.configure(text="")
            if auto_srt_path and os.path.isfile(auto_srt_path):
                self.log_message(f"辨識完成，字幕已存於：{auto_srt_path}")
                self.label_video_job_status.configure(text=f"✓ SRT 已儲存：{os.path.basename(auto_srt_path)}")
                self.btn_export_srt.configure(state="normal")
                self.btn_burn.configure(state="normal")
            else:
                self.log_message("語音辨識完成，但未偵測到字幕內容。")

    def _stop_video_progress(self) -> None:
        """重設影片分頁底部進度列與狀態列。"""
        self._transcribe_progress_active = False
        self._cancel_video_progress_timer()
        try:
            self.progress_video.stop()
        except Exception:
            pass
        self.progress_video.configure(mode="determinate")
        self.progress_video.set(0)
        self.label_video_job_status.configure(text="")
        print("", flush=True)  # 換行，避免接在進度列後面

    def _get_segments_for_export(self) -> list[dict]:
        """
        取得要匯出／單字幕燒錄用的段落。
        僅在勾選「使用翻譯後字幕」且有翻譯結果時採用譯文；否則一律用辨識結果（不必翻譯即可燒錄）。
        """
        if self.use_translated_for_export_var.get():
            return list(self.video_translated_segments or [])
        return self.video_segments

    def export_srt(self) -> None:
        """將目前字幕匯出為 SRT 檔。"""
        if self.use_translated_for_export_var.get() and not self.video_translated_segments:
            messagebox.showwarning("提示", "已勾選「使用翻譯後字幕」，請先執行「翻譯全部字幕」。")
            return
        segments = self._get_segments_for_export()
        if not segments:
            messagebox.showwarning(
                "提示",
                "尚無字幕內容，請先執行「語音轉文字」，或使用「載入 SRT 字幕檔」。",
            )
            return
        out_dir = self.video_output_dir_var.get()
        os.makedirs(out_dir, exist_ok=True)
        video_path = self.video_path_var.get()
        base = os.path.splitext(os.path.basename(video_path))[0] if video_path else "subtitle"
        srt_path = os.path.join(out_dir, f"{base}.srt")
        srt_content = segments_to_srt(segments)
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(srt_content)
        self.log_message(f"已匯出 SRT: {srt_path}")
        messagebox.showinfo("完成", f"SRT 已儲存至:\n{srt_path}")

    def start_burn_thread(self) -> None:
        """背景執行燒錄字幕進影片（可選雙字幕：原文＋譯文）。"""
        video_path = self.video_path_var.get().strip()
        if not video_path or not os.path.isfile(video_path):
            messagebox.showwarning("提示", "請先選擇影片檔。")
            return
        use_dual = self.dual_subs_var.get()
        use_ktv = self.ktv_mode_var.get()
        if use_dual and use_ktv:
            messagebox.showwarning("提示", "KTV 逐字模式僅支援原文單字幕，請取消「雙字幕」。")
            return
        if use_dual:
            if not self.video_segments:
                messagebox.showwarning(
                    "提示",
                    "尚無原文字幕，請先執行「語音轉文字」或「載入 SRT 字幕檔」。",
                )
                return
            if not self.video_translated_segments:
                messagebox.showwarning("提示", "請先按「翻譯全部字幕」再燒錄雙字幕。")
                return
        else:
            if self.use_translated_for_export_var.get() and not self.video_translated_segments:
                messagebox.showwarning("提示", "已勾選「使用翻譯後字幕」，請先執行「翻譯全部字幕」。")
                return
            segments = self._get_segments_for_export()
            if not segments:
                messagebox.showwarning(
                    "提示",
                    "尚無字幕內容，請先執行「語音轉文字」，或使用「載入 SRT 字幕檔」。",
                )
                return
        if use_ktv and not _segments_have_word_timestamps(self.video_segments):
            messagebox.showwarning(
                "提示",
                "KTV 逐字模式需要逐字時間軸，請先按「開始辨識」重新辨識。",
            )
            return
        out_dir = self.video_output_dir_var.get()
        os.makedirs(out_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(video_path))[0]
        if use_dual:
            out_path = os.path.join(out_dir, f"{base}_dual_subs.mp4")
            srt_orig = segments_to_srt(self.video_segments)
            srt_trans = segments_to_srt(self.video_translated_segments)
            self.btn_burn.configure(state="disabled", text="燒錄中...")
            self.progress_video.configure(mode="determinate")
            self.progress_video.set(0)
            if self._cached_video_duration_sec is None:
                self._cached_video_duration_sec = get_media_duration_seconds(video_path)
            dur_burn = self._cached_video_duration_sec
            if dur_burn:
                self.label_video_job_status.configure(
                    text=f"燒錄中… 0:00 / {format_hms_duration(dur_burn)}（0%）",
                )
            else:
                self.label_video_job_status.configure(text="燒錄中… 等待 ffmpeg 進度…")
            threading.Thread(
                target=self.run_burn_dual,
                args=(video_path, srt_orig, srt_trans, out_path),
                daemon=True,
            ).start()
        elif use_ktv:
            out_path = os.path.join(out_dir, f"{base}_ktv.mp4")
            self.btn_burn.configure(state="disabled", text="燒錄中...")
            self.progress_video.configure(mode="determinate")
            self.progress_video.set(0)
            if self._cached_video_duration_sec is None:
                self._cached_video_duration_sec = get_media_duration_seconds(video_path)
            dur_burn = self._cached_video_duration_sec
            if dur_burn:
                self.label_video_job_status.configure(
                    text=f"KTV 燒錄中… 0:00 / {format_hms_duration(dur_burn)}（0%）",
                )
            else:
                self.label_video_job_status.configure(text="KTV 燒錄中… 等待 ffmpeg 進度…")
            threading.Thread(target=self.run_burn_ktv, args=(video_path, out_path), daemon=True).start()
        else:
            out_path = os.path.join(out_dir, f"{base}_with_subs.mp4")
            srt_path = os.path.join(out_dir, f"{base}.srt")
            srt_content = segments_to_srt(self._get_segments_for_export())
            with open(srt_path, "w", encoding="utf-8") as f:
                f.write(srt_content)
            self.btn_burn.configure(state="disabled", text="燒錄中...")
            self.progress_video.configure(mode="determinate")
            self.progress_video.set(0)
            if self._cached_video_duration_sec is None:
                self._cached_video_duration_sec = get_media_duration_seconds(video_path)
            dur_burn = self._cached_video_duration_sec
            if dur_burn:
                self.label_video_job_status.configure(
                    text=f"燒錄中… 0:00 / {format_hms_duration(dur_burn)}（0%）",
                )
            else:
                self.label_video_job_status.configure(text="燒錄中… 等待 ffmpeg 進度…")
            threading.Thread(target=self.run_burn, args=(video_path, srt_path, out_path), daemon=True).start()

    def run_burn_ktv(self, video_path: str, output_path: str) -> None:
        """燒錄 KTV 逐字字幕（藍色，僅原文）。"""
        ass_path: str | None = None
        try:
            dur = self._cached_video_duration_sec
            if dur is None:
                dur = get_media_duration_seconds(video_path)

            ass_content = build_ktv_ass_content_from_segments(self.video_segments)
            if not ass_content.strip():
                raise RuntimeError("無法產生 KTV 字幕內容，請先確認有有效字幕段落。")
            ass_path = _write_temp_ass(ass_content)

            def report(c: float, t: float | None) -> None:
                self.after(0, lambda cc=c, tt=t: self._on_burn_progress_ui(cc, tt))

            burn_ass_subtitles_into_video(
                video_path,
                ass_path,
                output_path,
                total_duration_sec=dur,
                on_progress=report,
            )
            self.after(0, lambda: messagebox.showinfo("完成", f"已燒錄 KTV 字幕至:\n{output_path}"))
            self.log_message(f"已燒錄 KTV 字幕: {output_path}")
        except FileNotFoundError:
            self.after(0, lambda: messagebox.showerror("錯誤", "找不到 ffmpeg，請確認已安裝並在 PATH 中。"))
        except (subprocess.CalledProcessError, RuntimeError) as e:
            msg = str(e)
            if hasattr(e, "stderr") and e.stderr:
                msg = e.stderr.decode("utf-8", errors="replace").strip()[:1200]
            self.log_message(f"KTV 燒錄錯誤: {msg[:500]}")
            self.after(0, lambda m=msg: messagebox.showerror("錯誤", f"KTV 燒錄失敗:\n{m}"))
        except Exception as e:
            self.after(0, lambda m=str(e): messagebox.showerror("錯誤", m))
        finally:
            if ass_path:
                try:
                    os.unlink(ass_path)
                except OSError:
                    pass
            self.after(0, lambda: (self.btn_burn.configure(state="normal", text="燒錄字幕"), self._stop_video_progress()))

    def run_burn(self, video_path: str, srt_path: str, output_path: str) -> None:
        """燒錄單一字幕進影片，字體 16、約下方。"""
        try:
            dur = self._cached_video_duration_sec
            if dur is None:
                dur = get_media_duration_seconds(video_path)

            def report(c: float, t: float | None) -> None:
                self.after(0, lambda cc=c, tt=t: self._on_burn_progress_ui(cc, tt))

            burn_subtitles_into_video(
                video_path,
                srt_path,
                output_path,
                font_size=16,
                total_duration_sec=dur,
                on_progress=report,
            )
            self.after(0, lambda: messagebox.showinfo("完成", f"已燒錄字幕至:\n{output_path}"))
            self.log_message(f"已燒錄: {output_path}")
        except FileNotFoundError:
            self.after(0, lambda: messagebox.showerror("錯誤", "找不到 ffmpeg，請確認已安裝並在 PATH 中。"))
        except (subprocess.CalledProcessError, RuntimeError) as e:
            msg = str(e)
            if hasattr(e, "stderr") and e.stderr:
                msg = e.stderr.decode("utf-8", errors="replace").strip()[:1200]
            self.log_message(f"燒錄錯誤: {msg[:500]}")
            self.after(0, lambda m=msg: messagebox.showerror("錯誤", f"燒錄失敗:\n{m}"))
        except Exception as e:
            self.after(0, lambda m=str(e): messagebox.showerror("錯誤", m))
        finally:
            self.after(0, lambda: (self.btn_burn.configure(state="normal", text="燒錄字幕"), self._stop_video_progress()))

    def run_burn_dual(self, video_path: str, srt_content_original: str, srt_content_translated: str, output_path: str) -> None:
        """燒錄雙字幕（原文在上、譯文在下）。"""
        try:
            dur = self._cached_video_duration_sec
            if dur is None:
                dur = get_media_duration_seconds(video_path)

            def report(c: float, t: float | None) -> None:
                self.after(0, lambda cc=c, tt=t: self._on_burn_progress_ui(cc, tt))

            burn_dual_subtitles_into_video(
                video_path,
                srt_content_original,
                srt_content_translated,
                output_path,
                font_size_top=14,
                font_size_bottom=16,
                total_duration_sec=dur,
                on_progress=report,
            )
            self.after(0, lambda: messagebox.showinfo("完成", f"已燒錄雙字幕至:\n{output_path}"))
            self.log_message(f"已燒錄雙字幕: {output_path}")
        except FileNotFoundError:
            self.after(0, lambda: messagebox.showerror("錯誤", "找不到 ffmpeg，請確認已安裝並在 PATH 中。"))
        except (subprocess.CalledProcessError, RuntimeError) as e:
            msg = str(e)
            if hasattr(e, "stderr") and e.stderr:
                msg = e.stderr.decode("utf-8", errors="replace").strip()[:1200]
            self.log_message(f"燒錄錯誤: {msg[:500]}")
            self.after(0, lambda m=msg: messagebox.showerror("錯誤", f"雙字幕燒錄失敗:\n{m}"))
        except Exception as e:
            self.after(0, lambda m=str(e): messagebox.showerror("錯誤", m))
        finally:
            self.after(0, lambda: (self.btn_burn.configure(state="normal", text="燒錄字幕"), self._stop_video_progress()))

    def start_translate_segments_thread(self) -> None:
        """背景翻譯全部字幕段落。"""
        if not self.video_segments:
            messagebox.showwarning(
                "提示",
                "請先執行「語音轉文字」或「載入 SRT 字幕檔」。",
            )
            return
        self.btn_translate_segments.configure(state="disabled", text="翻譯中...")
        n_tr = sum(1 for s in self.video_segments if (s.get("text") or "").strip())
        self.progress_video.configure(mode="determinate")
        self.progress_video.set(0)
        self.label_video_job_status.configure(text=f"翻譯中… 0 / {n_tr} 句（0%）" if n_tr else "翻譯中…")
        threading.Thread(target=self.run_translate_segments, daemon=True).start()

    def run_translate_segments(self) -> None:
        """逐句翻譯字幕並更新 video_translated_segments 與文字框。"""
        try:
            target_lang = self.combo_video_tgt_lang.get()
            translated = []
            lines = []
            total_tr = sum(1 for s in self.video_segments if (s.get("text") or "").strip())
            done_tr = 0
            failed_count = 0
            failed_examples: list[str] = []
            for s in self.video_segments:
                text = (s.get("text") or "").strip()
                if not text:
                    translated.append(s)
                    continue
                translated_text = text
                last_err = ""
                # 單句失敗時保留原文，避免整體流程中斷。
                for attempt in range(3):
                    try:
                        t = translate_text(text, "auto", target_lang)
                        if t:
                            translated_text = t
                            last_err = ""
                            break
                        last_err = "翻譯服務回傳空值"
                    except Exception as e:
                        last_err = str(e)
                    if attempt < 2:
                        time.sleep(0.6 * (attempt + 1))
                if last_err:
                    failed_count += 1
                    if len(failed_examples) < 3:
                        failed_examples.append(last_err[:120])
                translated.append({**s, "text": translated_text})
                done_tr += 1
                if total_tr > 0:
                    self.after(
                        0,
                        lambda d=done_tr, tt=total_tr: self._on_translate_segment_progress_ui(d, tt),
                    )
                t0, t1 = s.get("start", 0), s.get("end", 0)
                lines.append(f"[{_sec_to_srt_time(t0)} --> {_sec_to_srt_time(t1)}] {translated_text}")
            self.video_translated_segments = translated
            text_content = "\n".join(lines)
            if failed_count:
                detail = f"（失敗 {failed_count} 句，已自動保留原文）"
                if failed_examples:
                    detail += f"\n範例錯誤: {' | '.join(failed_examples)}"
                self.after(0, lambda d=detail: self.log_message(f"字幕翻譯完成 {d}"))
            self.after(0, lambda: self._apply_translate_segments_result(text_content, None))
        except Exception as e:
            self.after(0, lambda m=str(e): self._apply_translate_segments_result("", m))
        finally:
            self.after(0, self._stop_video_progress)

    def _apply_translate_segments_result(self, text_content: str, error: str | None) -> None:
        self.btn_translate_segments.configure(state="normal", text="翻譯全部字幕")
        if error:
            messagebox.showerror("翻譯錯誤", error)
            return
        self.textbox_segments.delete("1.0", "end")
        self.textbox_segments.insert("1.0", text_content)
        self.log_message("字幕翻譯完成。若要以譯文匯出 SRT 或單字幕燒錄，請勾選「使用翻譯後字幕」。")


if __name__ == "__main__":
    try:
        _fault_dir = os.path.join(current_dir, "output")
        os.makedirs(_fault_dir, exist_ok=True)
        _fault_path = os.path.join(_fault_dir, "faulthandler.log")
        _fault_file = open(_fault_path, "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file, all_threads=True)
    except OSError:
        faulthandler.enable(all_threads=True)

    def _main_excepthook(exc_type, exc_value, exc_tb) -> None:
        tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        print(f"[未捕捉錯誤]\n{tb}", flush=True)
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("程式錯誤", f"{exc_value}\n\n詳細資訊已印在終端機。")
            root.destroy()
        except Exception:
            pass
        append_session_log(f"未捕捉錯誤: {exc_value}")
        input("\n按 Enter 關閉視窗…")

    sys.excepthook = _main_excepthook
    app = TranslationToolApp()
    app.mainloop()
