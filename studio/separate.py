"""Offline worker. Input is a 44.1 kHz stereo FLAC decoded by Studio's FFmpeg."""

import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from demucs.apply import apply_model
from demucs.htdemucs import HTDemucs
from demucs.pretrained import get_model

RATE = 44100


def separate(cpu=False):
    # htdemucs_ft assigns its vocals entirely to the fourth checkpoint.
    # Subtract that stem from the source to preserve the mix at 100%.
    cache = Path(torch.hub.get_dir()) / "checkpoints"
    sig = next((key for key in ("04573f0d", "955717e8") if list(cache.glob(key + "-*.th"))), None)
    if not sig:
        raise ValueError("缺少本機 Demucs 模型，請安裝 htdemucs_ft 或 htdemucs。")
    scalars = [
        (np._core.multiarray.scalar, "numpy.core.multiarray.scalar"),
        np.dtype,
        type(np.dtype("float64")),
        type(np.dtype("float32")),
        type(np.dtype("int64")),
    ]
    with torch.serialization.safe_globals([HTDemucs, Fraction, *scalars]):
        model = get_model(sig, repo=cache)
    voice = model.sources.index("vocals")
    device = "cuda" if not cpu and torch.cuda.is_available() else "cpu"
    print("device=" + device, flush=True)
    folder = Path("result")
    folder.mkdir(exist_ok=True)
    opts = {"mode": "w", "samplerate": RATE, "channels": 2, "subtype": "PCM_24"}
    with (
        sf.SoundFile("source.flac") as src,
        sf.SoundFile(folder / "vocals.flac", **opts) as vocal,
        sf.SoundFile(folder / "music.flac", **opts) as music,
        torch.no_grad(),
    ):
        if not len(src) or src.channels != 2 or src.samplerate != RATE:
            raise ValueError("無法讀取原片音軌")
        # Bound memory even for long videos. Blend adjacent windows, keeping
        # their overlap only once so the sample count never drifts.
        step = RATE * 30
        overlap = RATE * 2
        tail = None
        for pos in range(0, len(src), step):
            src.seek(pos)
            samples = src.read(step + overlap, dtype="float32")
            x = torch.from_numpy(samples.T.copy())
            ref = x.mean(0)
            scale = ref.std(unbiased=False)
            if scale > 1e-7:
                audio = (x - ref.mean()) / scale
                stems = apply_model(model, audio[None], device=device, shifts=0, split=True, overlap=0.25)
                y = (stems[0, voice].cpu() * scale + ref.mean()).T.numpy().copy()
                del stems
            else:
                y = np.zeros_like(samples)
            if not np.isfinite(y).all():
                raise ValueError("人聲分離產生異常數值")
            if tail is not None:
                fade = np.linspace(0, 1, len(tail), dtype="float32")[:, None]
                y[: len(tail)] = tail * (1 - fade) + y[: len(tail)] * fade
            count = min(len(y), step)
            tail = y[count:].copy()
            vocal.write(y[:count])
            music.write(samples[:count] - y[:count])
            print(f"step={min(99, int((pos + count) * 100 / len(src)))}", flush=True)
    if any(
        sf.info(folder / file).frames != sf.info("source.flac").frames
        for file in ("vocals.flac", "music.flac")
    ):
        raise ValueError("分離音軌長度不完整")


if __name__ == "__main__":
    try:
        separate("--cpu" in sys.argv)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error={exc}", flush=True)
        sys.exit(1)
