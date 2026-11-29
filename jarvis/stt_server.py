"""Своё распознавание речи: GigaAM (через onnx-asr) за интерфейсом OpenAI `/v1/audio/transcriptions`.

Whisper на процессоре тратит на любую реплику больше двух секунд: он всегда обрабатывает окно в
30 секунд. GigaAM — русская модель, короткую фразу распознаёт за доли секунды и не сочиняет текст
на тишине. Ядро ходит сюда так же, как в Whisper: достаточно поменять `JARVIS_STT_URL`.

Запуск (Python 3.13, набор зависимостей stt):
    uv run --python 3.13 --extra voice --extra stt python -m jarvis.stt_server
"""
from __future__ import annotations

import argparse
import asyncio
import io
import os
import shutil
import subprocess
import time
import wave

import numpy as np
from fastapi import FastAPI, HTTPException, Request

RATES = {8000, 16000, 22050, 24000, 32000, 44100, 48000}  # частоты, которые модель принимает сама
MAX_BYTES = 30 * 1024 * 1024
DEFAULT_MODEL = "gigaam-v3-e2e-ctc"  # с пунктуацией и числами цифрами
TARGET_LEVEL = 0.05   # уровень речи после выравнивания (−26 дБ): RMS кадров, 90-й процентиль
MAX_GAIN = 10.0       # не больше +20 дБ: тихий микрофон поднимается, тишина и шум — нет
SILENCE_LEVEL = 1e-4  # тише −80 дБ — это тишина, её не трогаем
PEAK = 0.95


class DecodeError(Exception):
    pass


def decode(data: bytes) -> tuple[np.ndarray, int]:
    """Звук из файла → отсчёты float32 моно и частота. WAV читается сам, остальное — через ffmpeg."""
    if data[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(data)) as w:
                rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
                raw = w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            rate = width = channels = 0
        if width == 2 and rate in RATES and channels:
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
            return (x.reshape(-1, channels).mean(axis=1) if channels > 1 else x), rate
    if not shutil.which("ffmpeg"):
        raise DecodeError("этот формат читается только через ffmpeg, а он не установлен")
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", "16000", "pipe:1"],
                       input=data, capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise DecodeError(f"не удалось прочитать звук: {p.stderr.decode(errors='replace')[:200]}")
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768, 16000


def prepare(x: np.ndarray, rate: int, *, target: float = TARGET_LEVEL, max_gain: float = MAX_GAIN,
            boost_only: bool = True) -> np.ndarray:
    """Выравнивает громкость перед распознаванием.

    Убирает постоянную составляющую и усиливает речь до `target`: уровень речи — 90-й процентиль
    громкости кадров по 20 мс, так паузы между словами его не занижают. Усиление ограничено
    `max_gain`, чтобы тишину и шум не раздувало, и пиком 0,95, чтобы не было перегрузки. Громкую
    запись по умолчанию не ослабляет (boost_only). Почти полную тишину оставляет как есть.
    """
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return x
    x = x - np.float32(x.mean())
    frame = max(rate // 50, 1)
    n = x.size // frame
    frames = x[: n * frame].reshape(n, frame) if n else x[None, :]
    level = float(np.percentile(np.sqrt(np.mean(frames ** 2, axis=1)), 90))
    peak = float(np.abs(x).max())
    if level < SILENCE_LEVEL or peak == 0:
        return x
    gain = min(target / level, max_gain, PEAK / peak)
    if boost_only:
        gain = max(gain, 1.0)  # громкое не трогаем; запись с пиком выше PEAK тоже остаётся как есть
    return x if gain == 1.0 else (x * np.float32(gain)).astype(np.float32)


def env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    return default if not value else value not in ("0", "false", "no", "off", "нет")


def create_app(recognize, name: str = DEFAULT_MODEL, normalize: bool = True) -> FastAPI:
    """recognize(samples, rate) -> str — сама модель; в тестах подменяется.

    normalize — выравнивать громкость (prepare) перед распознаванием.
    """
    app = FastAPI(title="Jarvis STT")
    lock = asyncio.Lock()  # модель одна: реплики распознаются по очереди

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "model": name, "normalize": normalize}

    @app.post("/v1/audio/transcriptions")
    async def transcribe(request: Request) -> dict:
        form = await request.form()  # language, model и prompt принимаются, но модели не нужны
        file = form.get("file")
        if file is None or not hasattr(file, "read"):
            raise HTTPException(422, "нужно поле file со звуком")
        data = await file.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "файл слишком большой")
        try:
            samples, rate = await asyncio.to_thread(decode, data)
        except DecodeError as e:
            raise HTTPException(400, str(e)) from e
        if samples.size < rate // 10:  # короче 0,1 с — распознавать нечего
            return {"text": "", "duration": samples.size / rate, "took": 0.0}
        if normalize:
            samples = prepare(samples, rate)
        started = time.monotonic()
        async with lock:
            text = await asyncio.to_thread(recognize, samples, rate)
        return {"text": (text or "").strip(), "duration": round(samples.size / rate, 2),
                "took": round(time.monotonic() - started, 3)}

    return app


def load(name: str = DEFAULT_MODEL, quantization: str | None = "int8"):
    """Загружает модель; при первом запуске onnx-asr скачивает её с Hugging Face (~225 МБ)."""
    import onnx_asr

    model = onnx_asr.load_model(name, quantization=quantization or None)
    return lambda samples, rate: model.recognize(samples, sample_rate=rate)


def main() -> None:
    import uvicorn

    p = argparse.ArgumentParser(description="Сервер распознавания речи Jarvis (GigaAM)")
    p.add_argument("--host", default=os.getenv("JARVIS_STT_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.getenv("JARVIS_STT_PORT", "5006")))
    p.add_argument("--model", default=os.getenv("JARVIS_STT_ENGINE", DEFAULT_MODEL),
                   help="имя модели onnx-asr: gigaam-v3-e2e-ctc, gigaam-v3-ctc, gigaam-v3-e2e-rnnt …")
    p.add_argument("--quantization", default="int8", help="int8 — быстрее и втрое меньше; пусто — полная модель")
    p.add_argument("--normalize", action=argparse.BooleanOptionalAction,
                   default=env_flag("JARVIS_STT_NORMALIZE", True),
                   help="выравнивать громкость перед распознаванием (JARVIS_STT_NORMALIZE, по умолчанию да)")
    args = p.parse_args()
    print(f"Загружаю {args.model}…")
    recognize = load(args.model, args.quantization)
    recognize(np.zeros(16000, dtype=np.float32), 16000)  # прогрев: первая реплика не должна ждать
    uvicorn.run(create_app(recognize, args.model, args.normalize), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
