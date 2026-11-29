"""Замер качества распознавания речи: WER и время на реплику для модели onnx-asr.

Берёт настоящие записи с точной расшифровкой из data/voices (*.wav + *.txt) и прогоняет каждую
в нескольких условиях:
    как есть        — файл без изменений, в своей частоте;
    16 кГц          — пересчёт в 16 кГц через ffmpeg (так звук приходит от клиента);
    ×0,25           — тихий микрофон (у владельца усиление около 25 %), от записи в 16 кГц;
    ×0,25 + шум     — то же плюс белый шум с отношением сигнал/шум около 15 дБ;
    ×0,1            — совсем тихий микрофон.
После усиления и шума звук снова округляется до 16 бит, как у настоящего микрофона.

WER считается по словам после приведения к нижнему регистру, удаления пунктуации и замены ё на е.
Время — среднее на реплику (с подготовкой звука, если она включена), после прогрева модели.
Шум генерируется с фиксированным зерном: прогоны воспроизводимы.

Модели не скачиваются: загрузка идёт только из кэша Hugging Face (offline).

Запуск (окружение голоса, Python 3.13):
    PYTHONPATH=. ~/.local/share/jarvis/venv-voice/bin/python scripts/stt_bench.py
    … --model gigaam-v3-e2e-rnnt --quantization int8 --normalize both --show
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.stt_server import decode, prepare  # noqa: E402

SEED = 20261120


def words(text: str) -> list[str]:
    """Нормализация для WER: нижний регистр, ё→е, без пунктуации.

    Дефис склеивает слово, а не делит его: «что-то» → «чтото», «Э-э-э» → «эээ» — иначе одно
    по-разному записанное слово считалось бы двумя-тремя ошибками.
    """
    text = text.lower().replace("ё", "е").replace("-", "")
    return re.sub(r"[^\w\s]|_", " ", text).split()


def edit_distance(ref: list[str], hyp: list[str]) -> int:
    row = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, row[0] = row[0], i
        for j, h in enumerate(hyp, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (r != h))
    return row[-1]


def to_pcm16(x: np.ndarray) -> np.ndarray:
    """Округление до 16 бит с ограничением, как у настоящего микрофона."""
    return (np.clip(np.round(x * 32768), -32768, 32767) / 32768).astype(np.float32)


def resample16(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == 16000:
        return x
    if not shutil.which("ffmpeg"):
        sys.exit("для пересчёта частоты нужен ffmpeg")
    p = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                        "-f", "f32le", "-ar", "16000", "-ac", "1", "pipe:1"],
                       input=x.astype(np.float32).tobytes(), capture_output=True, check=True)
    return to_pcm16(np.frombuffer(p.stdout, dtype=np.float32))


def with_noise(x: np.ndarray, snr_db: float, rng: np.random.Generator) -> np.ndarray:
    power = float(np.mean(x ** 2))
    return x + rng.normal(0, np.sqrt(power / 10 ** (snr_db / 10)), x.size).astype(np.float32)


def conditions(x: np.ndarray, rate: int, seed: int) -> dict[str, tuple[np.ndarray, int]]:
    x16 = resample16(x, rate)
    rng = np.random.default_rng(seed)
    return {
        "как есть": (x, rate),
        "16 кГц": (x16, 16000),
        "×0,25": (to_pcm16(x16 * 0.25), 16000),
        "×0,25 + шум 15 дБ": (to_pcm16(with_noise(x16 * 0.25, 15, rng)), 16000),
        "×0,1": (to_pcm16(x16 * 0.1), 16000),
    }


def load_model(name: str, quantization: str | None):
    os.environ["HF_HUB_OFFLINE"] = "1"  # только кэш: веса моделей бенчмарк не скачивает
    import onnx_asr

    try:
        return onnx_asr.load_model(name, quantization=quantization)
    except Exception as e:  # noqa: BLE001 — нет файла в кэше: у huggingface_hub своё исключение
        sys.exit(f"модели {name} ({quantization or 'fp32'}) нет в кэше, а скачивать её бенчмарк не будет: {e}")


def run(model, clips, normalize: bool, repeat: int, seed: int, show: bool) -> dict[str, tuple[float, float]]:
    errors: dict[str, int] = {}
    total: dict[str, int] = {}
    took: dict[str, list[float]] = {}
    for k, (name, x, rate, ref) in enumerate(clips):
        for cond, (y, r) in conditions(x, rate, seed + k).items():
            times, text = [], ""
            for _ in range(repeat):
                started = time.perf_counter()
                z = prepare(y, r) if normalize else y
                text = model.recognize(z, sample_rate=r)
                times.append(time.perf_counter() - started)
            ref_w, hyp_w = words(ref), words(text)
            errors[cond] = errors.get(cond, 0) + edit_distance(ref_w, hyp_w)
            total[cond] = total.get(cond, 0) + len(ref_w)
            took.setdefault(cond, []).append(float(np.mean(times)))
            if show:
                print(f"  [{cond}] {name}: {text}")
    return {c: (errors[c] / total[c], float(np.mean(took[c]))) for c in errors}


def main() -> None:
    p = argparse.ArgumentParser(description="WER и задержка распознавания речи на data/voices")
    p.add_argument("--model", default="gigaam-v3-e2e-ctc")
    p.add_argument("--quantization", default="int8", help="int8 или пусто/none для полной модели")
    p.add_argument("--dir", type=Path, default=ROOT / "data" / "voices")
    p.add_argument("--normalize", choices=["off", "on", "both"], default="both",
                   help="подготовка звука из jarvis.stt_server.prepare до распознавания")
    p.add_argument("--repeat", type=int, default=3, help="повторов на реплику для замера времени")
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--show", action="store_true", help="печатать распознанный текст")
    args = p.parse_args()
    quant = None if args.quantization.lower() in ("", "none", "fp32") else args.quantization

    clips = []
    for wav in sorted(args.dir.glob("*.wav")):
        txt = wav.with_suffix(".txt")
        if txt.exists():
            x, rate = decode(wav.read_bytes())
            clips.append((wav.stem, x, rate, txt.read_text(encoding="utf-8")))
    if not clips:
        sys.exit(f"в {args.dir} нет пар .wav + .txt")

    model = load_model(args.model, quant)
    model.recognize(np.zeros(16000, dtype=np.float32), sample_rate=16000)  # прогрев
    modes = {"off": [False], "on": [True], "both": [False, True]}[args.normalize]
    print(f"{args.model} ({quant or 'fp32'}), записей: {len(clips)}, "
          f"слов: {sum(len(words(c[3])) for c in clips)}, повторов: {args.repeat}")
    results = {}
    for mode in modes:
        if args.show:
            print(f"подготовка {'вкл' if mode else 'выкл'}:")
        results[mode] = run(model, clips, mode, args.repeat, args.seed, args.show)

    head = f"{'условие':<20}" + "".join(f"{'WER ' + ('норм.' if m else 'сырой'):>12}{'мс':>8}" for m in modes)
    print(head)
    for cond in results[modes[0]]:
        print(f"{cond:<20}" + "".join(f"{results[m][cond][0]:>11.1%} {results[m][cond][1] * 1000:>7.0f}" for m in modes))


if __name__ == "__main__":
    main()
