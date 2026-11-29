import io
import wave

import pytest

np = pytest.importorskip("numpy")  # сервер распознавания живёт в окружении голоса (Python 3.13)

from fastapi.testclient import TestClient  # noqa: E402

from jarvis.speech import pcm_to_wav  # noqa: E402
from jarvis.stt_server import MAX_GAIN, TARGET_LEVEL, DecodeError, create_app, decode, env_flag, prepare  # noqa: E402


def wav(rate=16000, seconds=1.0, channels=1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(np.full(int(rate * seconds) * channels, 8000, dtype=np.int16).tobytes())
    return buf.getvalue()


def test_decode_reads_wav_itself():
    x, rate = decode(pcm_to_wav(np.full(1600, 16384, dtype=np.int16).tobytes(), 16000))
    assert rate == 16000 and x.dtype == np.float32 and x.shape == (1600,) and abs(x[0] - 0.5) < 1e-6
    x, rate = decode(wav(rate=22050, channels=2))          # звук Piper и стерео — без ffmpeg
    assert rate == 22050 and x.shape == (22050,)


def test_decode_reports_garbage(monkeypatch):
    with pytest.raises(DecodeError):
        decode("это не звук".encode())
    monkeypatch.setattr("jarvis.stt_server.shutil.which", lambda name: None)
    with pytest.raises(DecodeError, match="ffmpeg"):
        decode(b"OggS....")


def test_server_speaks_the_whisper_api():
    seen = []

    def recognize(samples, rate):
        seen.append((samples.size, rate))
        return " Джарвис, включи свет. "

    c = TestClient(create_app(recognize, "fake"))
    assert c.get("/health").json() == {"ok": True, "model": "fake", "normalize": True}
    # ядро шлёт те же поля, что и Whisper: лишние принимаются молча
    r = c.post("/v1/audio/transcriptions", files={"file": ("a.wav", wav(), "audio/wav")},
               data={"language": "ru", "model": "whatever", "prompt": "Стоп.", "response_format": "verbose_json"})
    assert r.status_code == 200 and r.json()["text"] == "Джарвис, включи свет." and r.json()["duration"] == 1.0
    assert seen == [(16000, 16000)]
    r = c.post("/v1/audio/transcriptions", files={"file": ("a.wav", wav(seconds=0.05), "audio/wav")})
    assert r.json()["text"] == "" and len(seen) == 1       # щелчок короче 0,1 с модели не отдаём
    assert c.post("/v1/audio/transcriptions", data={"language": "ru"}).status_code == 422
    assert c.post("/v1/audio/transcriptions", files={"file": ("a.bin", "мусор".encode(), "audio/wav")}).status_code == 400


def speech(level, rate=16000, seconds=1.0, dc=0.0):
    """Тон 220 Гц с паузами — уровень речи (90-й процентиль RMS кадров) равен level."""
    t = np.arange(int(rate * seconds)) / rate
    x = np.sin(2 * np.pi * 220 * t) * level * np.sqrt(2)
    x[: rate // 5] = 0                                      # пауза в начале не должна занижать уровень
    return (x + dc).astype(np.float32)


def level(x, rate=16000):
    n = rate // 50
    return float(np.percentile(np.sqrt((x[: x.size // n * n].reshape(-1, n) ** 2).mean(1)), 90))


def test_prepare_lifts_a_quiet_mic_and_removes_dc():
    x = prepare(speech(0.025, dc=0.01), 16000)              # микрофон на 25 % и смещение нуля
    assert x.dtype == np.float32 and abs(float(x.mean())) < 1e-3
    assert level(x) == pytest.approx(TARGET_LEVEL, rel=0.05)


def test_prepare_caps_gain_and_peak():
    x = prepare(speech(0.001), 16000)                       # почти тишина: не больше MAX_GAIN
    assert level(x) == pytest.approx(0.001 * MAX_GAIN, rel=0.05)
    spiky = speech(0.02)
    spiky[5000] = 0.5                                       # щелчок: усиление ограничено пиком
    assert float(np.abs(prepare(spiky, 16000)).max()) <= 0.95 + 1e-6


def test_prepare_leaves_loud_and_silent_audio_alone():
    loud = speech(0.3)
    assert np.allclose(prepare(loud, 16000), loud - loud.mean(), atol=1e-6)   # громкое не ослабляем
    assert not np.any(prepare(np.zeros(16000, dtype=np.float32), 16000))     # тишину не раздуваем
    assert prepare(np.zeros(0, dtype=np.float32), 16000).size == 0
    assert prepare(speech(0.05, rate=44100), 44100).size == 44100


def test_server_normalizes_only_when_asked(monkeypatch):
    seen = []
    quiet = pcm_to_wav((speech(0.02) * 32767).astype(np.int16).tobytes(), 16000)
    for normalize in (True, False):
        c = TestClient(create_app(lambda samples, rate: seen.append(level(samples)) or "", "fake", normalize))
        c.post("/v1/audio/transcriptions", files={"file": ("a.wav", quiet, "audio/wav")})
    assert seen[0] == pytest.approx(TARGET_LEVEL, rel=0.05) and seen[1] == pytest.approx(0.02, rel=0.05)
    monkeypatch.setenv("JARVIS_STT_NORMALIZE", "0")
    assert env_flag("JARVIS_STT_NORMALIZE", True) is False
    monkeypatch.setenv("JARVIS_STT_NORMALIZE", "")
    assert env_flag("JARVIS_STT_NORMALIZE", True) is True
