"""Isolated subtitle translation. Only an explicitly selected online target uses Google."""

import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

LOCAL = "local-en-zh-TW"


class TranslationError(Exception):
    pass


def batches(lines, limit=12):
    group = []
    size = 0
    for line in lines:
        if group and (len(group) >= limit or size + len(line) > 1000):
            yield group
            group, size = [], 0
        group.append(line)
        size += len(line)
    if group:
        yield group


def local_groups(lines):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", USE_TF="0", USE_FLAX="0")
    try:
        import torch
        from opencc import OpenCC
        from transformers.utils import import_utils

        # Marian never uses sklearn. Avoid importing its optional binary extensions
        # in this isolated worker when the system NumPy version is incompatible.
        import_utils._sklearn_available = False
        from transformers import MarianMTModel, MarianTokenizer

        name = "Helsinki-NLP/opus-mt-en-zh"
        tokenizer = MarianTokenizer.from_pretrained(name, local_files_only=True)
        model = MarianMTModel.from_pretrained(name, local_files_only=True).eval()
        converter = OpenCC("s2twp")
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise TranslationError("無法載入本機英翻繁中模型。請檢查 MarianMT、OpenCC 與本機模型檔案。") from exc
    device = "cuda" if torch.cuda.is_available() else "cpu"
    try:
        model.to(device)
    except RuntimeError:
        device = "cpu"
        model.to(device)
    with torch.inference_mode():
        for group in batches(lines):
            inputs = tokenizer(group, return_tensors="pt", padding=True)
            if inputs.input_ids.shape[1] > model.config.max_position_embeddings:
                raise TranslationError("單句超過本機模型的長度上限，請拆分過長的字幕。")
            try:
                output = model.generate(**inputs.to(device), max_new_tokens=256, num_beams=3)
            except RuntimeError:
                if device == "cpu":
                    raise
                device = "cpu"
                model.to(device)
                output = model.generate(**inputs.to(device), max_new_tokens=256, num_beams=3)
            yield (
                group,
                [
                    converter.convert(t.strip())
                    for t in tokenizer.batch_decode(output, skip_special_tokens=True)
                ],
            )


MARKER = re.compile(r"\[\[\s*(\d+)\s*\]\]")


def unpack(text, count):
    parts = MARKER.split(text)
    if parts[0].strip() or parts[1::2] != [str(1001 + i) for i in range(count)]:
        return None
    values = [v.strip() for v in parts[2::2]]
    return values if all(values) else None


def online_groups(lines, target):
    from deep_translator import GoogleTranslator
    from deep_translator.exceptions import (
        RequestError,
        TooManyRequests,
        TranslationNotFound,
    )
    from requests.exceptions import RequestException

    translator = GoogleTranslator(source="auto", target=target)
    last_request = None

    def request(text):
        nonlocal last_request
        if len(text) >= 5000:
            raise TranslationError("單句太長，請先拆分字幕。")
        for delay in (0, 10, 30, 60):
            if delay:
                print(f"waiting={delay}", flush=True)
                time.sleep(delay)
            elif last_request is not None:
                time.sleep(max(0, 1.2 - (time.monotonic() - last_request)))
            print("waiting=0", flush=True)
            last_request = time.monotonic()
            try:
                return (translator.translate(text) or "").strip()
            except TooManyRequests:
                error = "Google 暫時限制翻譯請求。"
            except (RequestException, RequestError):
                error = "暫時無法連線至 Google 翻譯。"
            except TranslationNotFound:
                return ""
        raise TranslationError(error)

    for group in batches(lines):
        if len(group) > 1 and not any(MARKER.search(line) for line in group):
            payload = "\n".join(f"[[{1001 + i}]] {line}" for i, line in enumerate(group))
            translated = unpack(request(payload), len(group))
            if translated:
                yield group, translated
                continue
        # Never guess alignment when the service changed or dropped a marker.
        for line in group:
            yield [line], [request(line)]


def translate(source, target, folder):
    lines = [s.strip() for s in source]
    counts = Counter(s for s in lines if s)
    key = hashlib.sha256(json.dumps([target, lines], ensure_ascii=False).encode()).hexdigest()
    checkpoint = folder / (key + ".json")
    folder.mkdir(parents=True, exist_ok=True)
    done = {}
    if checkpoint.exists():
        try:
            data = json.loads(checkpoint.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                done = {s: t for s, t in data.items() if s in counts and isinstance(t, str) and t.strip()}
        except (OSError, ValueError):
            pass
    pending = [s for s in counts if s not in done]
    progress = len(lines) - sum(counts[s] for s in pending)
    print(f"step={progress}", flush=True)
    if pending:
        groups = local_groups(pending) if target == LOCAL else online_groups(pending, target)
        for group, translated in groups:
            if len(group) != len(translated) or not all(t.strip() for t in translated):
                raise TranslationError("部分字幕沒有收到譯文，已停止以避免錯位。")
            done.update(zip(group, translated))
            temp = checkpoint.with_suffix(".tmp")
            temp.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            temp.replace(checkpoint)
            progress += sum(counts[s] for s in group)
            print(f"step={progress}", flush=True)
    return [done[s] if s else "" for s in lines], checkpoint


def main():
    target = sys.argv[1]
    folder = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else Path(os.getenv("LOCALAPPDATA", ".")) / "Shimu Studio" / "翻譯進度"
    )
    try:
        source = json.loads(Path("source.json").read_text(encoding="utf-8"))
        results, checkpoint = translate(source, target, folder)
        Path("translation.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
        checkpoint.unlink(missing_ok=True)
    except (TranslationError, OSError, RuntimeError, ValueError, ImportError) as exc:
        error = str(exc) if isinstance(exc, TranslationError) else f"翻譯失敗（{type(exc).__name__}）。"
        message = error + "原稿未變更。稍後再按「翻譯」選同一語言，即可從已儲存的進度繼續。"
        if target == "zh-TW":
            message += "英文字幕也可改選「本機英翻繁中」。"
        print("error=" + message, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
