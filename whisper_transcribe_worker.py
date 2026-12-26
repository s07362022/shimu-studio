# -*- coding: utf-8 -*-
"""
Whisper 辨識子程序（與 GUI 完全分離）。
CUDA / ctranslate2 原生崩潰時只會結束此程序，不會拖垮 translation_tool 視窗。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import traceback


def _configure_utf8_stdio() -> None:
    """Keep worker output decodable by the GUI process."""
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


def _atomic_write_json(path: str, data: dict) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _write_result(result_path: str, payload: dict) -> None:
    _atomic_write_json(result_path, payload)


def main() -> int:
    parser = argparse.ArgumentParser(description="Whisper transcribe worker (subprocess)")
    parser.add_argument("--video", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--model", default="base")
    parser.add_argument("--lang", default="")
    parser.add_argument("--audio-mode", choices=("auto", "music", "speech"), default="speech")
    parser.add_argument("--cuda", action="store_true")
    parser.add_argument("--word-ts", action="store_true")
    parser.add_argument("--keep-words", action="store_true")
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--status-file", required=True)
    parser.add_argument("--result-file", required=True)
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    from translation_tool import (
        _sec_to_srt_time,
        extract_audio_wav_16k_mono,
        media_should_prefetch_whisper_audio,
        save_segments_srt,
        transcribe_audio_with_whisper,
    )

    video_path = os.path.abspath(args.video)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(video_path))[0]
    srt_path = os.path.join(out_dir, f"{base}.srt")
    segments_path = os.path.join(out_dir, f"{base}_segments.json")
    lang_code = args.lang.strip() or None
    duration = float(args.duration or 0.0)
    status_path = args.status_file
    result_path = args.result_file

    collected: list[dict] = []
    tmp_wav: str | None = None

    def write_status(phase: str, **extra: object) -> None:
        payload: dict = {
            "phase": phase,
            "segment_count": len(collected),
            "duration": duration,
            "srt_path": srt_path,
        }
        if collected:
            payload["last_end"] = float(collected[-1].get("end") or 0.0)
            payload["last_line"] = (collected[-1].get("text") or "").strip()[:200]
        payload.update(extra)
        _atomic_write_json(status_path, payload)

    def on_segment(seg: dict) -> None:
        t0 = float(seg.get("start") or 0.0)
        t1 = float(seg.get("end") or 0.0)
        text = (seg.get("text") or "").strip()
        if not text:
            return
        entry: dict = {"start": t0, "end": t1, "text": text}
        if args.keep_words and seg.get("words"):
            entry["words"] = seg["words"]
        collected.append(entry)
        line = f"[{_sec_to_srt_time(t0)} --> {_sec_to_srt_time(t1)}] {text}"
        print(line, flush=True)
        n = len(collected)
        if n == 1 or n % 15 == 0:
            try:
                save_segments_srt(collected, srt_path)
            except OSError:
                pass
            write_status("transcribe")

    def phase_hook(phase: str) -> None:
        if phase == "load_model":
            collected.clear()
        write_status(phase)

    try:
        write_status("starting")
        whisper_input = video_path
        if media_should_prefetch_whisper_audio(video_path):
            write_status("ffmpeg_extract")
            print("[worker] ffmpeg 抽出 16kHz 音訊…", flush=True)
            fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="fw_audio_", dir=tempfile.gettempdir())
            os.close(fd)
            tmp_wav = tmp_path
            extract_audio_wav_16k_mono(video_path, tmp_wav)
            whisper_input = tmp_wav
            print("[worker] 音訊抽出完成", flush=True)

        write_status("before_model")
        use_vad = None
        if args.audio_mode == "music" or 0 < duration < 15.0:
            use_vad = False
        if args.audio_mode == "music":
            args.word_ts = True

        print(
            f"[worker] model={args.model} cuda={args.cuda} word_ts={args.word_ts} lang={lang_code or 'auto'}",
            flush=True,
        )

        try:
            result = transcribe_audio_with_whisper(
                whisper_input,
                model_size=args.model,
                language=lang_code,
                word_timestamps=args.word_ts,
                use_cuda=args.cuda,
                auto_vad=args.audio_mode == "auto",
                on_segment=on_segment,
                log_progress=True,
                phase_hook=phase_hook,
                vad_filter=use_vad,
            )
        except Exception as e:
            if not args.cuda:
                raise
            print(f"[worker] GPU 失敗，改 CPU: {e}", flush=True)
            write_status("cpu_retry")
            result = transcribe_audio_with_whisper(
                whisper_input,
                model_size=args.model,
                language=lang_code,
                word_timestamps=args.word_ts,
                use_cuda=False,
                auto_vad=args.audio_mode == "auto",
                on_segment=on_segment,
                log_progress=True,
                phase_hook=phase_hook,
                vad_filter=use_vad,
            )

        if not collected:
            for seg in result.get("segments") or []:
                on_segment(seg)

        if not args.keep_words:
            for seg in collected:
                seg.pop("words", None)

        save_segments_srt(collected, srt_path)
        with open(segments_path, "w", encoding="utf-8") as f:
            json.dump(collected, f, ensure_ascii=False)

        write_status("done", ok=True)
        _write_result(
            result_path,
            {
                "ok": True,
                "srt_path": srt_path,
                "segments_file": segments_path,
                "segment_count": len(collected),
                "error": None,
            },
        )
        print(f"[worker] 完成 {len(collected)} 段 → {srt_path}", flush=True)
        return 0
    except Exception as e:
        tb = traceback.format_exc()
        print(f"[worker] 失敗:\n{tb}", flush=True)
        segments_file = None
        if collected:
            try:
                save_segments_srt(collected, srt_path)
                with open(segments_path, "w", encoding="utf-8") as f:
                    json.dump(collected, f, ensure_ascii=False)
                segments_file = segments_path
            except OSError:
                pass
        write_status("error", ok=False, error=str(e))
        _write_result(
            result_path,
            {
                "ok": False,
                "srt_path": srt_path if os.path.isfile(srt_path) else None,
                "segments_file": segments_file,
                "segment_count": len(collected),
                "error": str(e),
            },
        )
        return 1
    finally:
        if tmp_wav:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
