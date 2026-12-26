"""Clip-specific, immutable track cache shared by playback and export."""

import hashlib
from pathlib import Path


def stem_folder(home, clip):
    path = Path(clip["path"]).resolve()
    info = path.stat()
    key = f"demucs-v1|{path}|{info.st_size}|{info.st_mtime_ns}"
    return Path(home) / "分離音軌" / hashlib.sha256(key.encode()).hexdigest()[:32]


def ready(folder):
    try:
        return all((folder / name).stat().st_size > 0 for name in ("vocals.flac", "music.flac"))
    except OSError:
        return False


def track_inputs(c, folder):
    """Inputs after video #0 and output mapping used for both WAV and video."""
    if c["sound"] == "original":
        return [], ["-map", "0:a:0?"]
    if not folder or not ready(folder):
        raise ValueError("分離音軌不存在，請在「AI 音訊」重新分離，或改回原音。")
    voice = ["-i", str(folder / "vocals.flac")]
    music = ["-i", str(folder / "music.flac")]
    if c["sound"] == "voice":
        return voice, ["-map", "1:a:0"]
    if not c["voice_level"]:
        return music, ["-map", "1:a:0"]
    gain = c["voice_level"] / 100
    mix = f"[1:a][2:a]amix=inputs=2:weights='1 {gain}':normalize=0:duration=first[mix]"
    return music + voice, ["-filter_complex", mix, "-map", "[mix]"]
