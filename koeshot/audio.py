"""マイク録音（押している間だけ）と合図音。"""
from __future__ import annotations

import math
import struct
import tempfile
import threading
import wave
import winsound
from pathlib import Path

import numpy as np
import sounddevice as sd

RATE = 16000  # Whisper の入力サンプルレート


def _resolve_device(spec):
    if spec is None or spec == "":
        return None
    if isinstance(spec, int):
        return spec
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and str(spec).lower() in d["name"].lower():
            return i
    print(f"[audio] マイク '{spec}' が見つからないので既定のデバイスを使います")
    return None


class Recorder:
    def __init__(self, device=None):
        self.device = _resolve_device(device)
        self._chunks: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._rate = RATE
        self._lock = threading.Lock()
        self.level = 0.0  # 0..1 くらいの音量（オーバーレイ表示用）

    def _callback(self, indata, frames, time_info, status):
        mono = indata[:, 0].copy()
        with self._lock:
            self._chunks.append(mono)
        rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
        self.level = min(1.0, rms * 8)

    def start(self) -> None:
        self._chunks = []
        self.level = 0.0
        try:
            self._rate = RATE
            self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", device=self.device, callback=self._callback)
        except Exception:
            # 16kHz を受け付けないデバイスはネイティブのレートで録って後で変換
            self._rate = int(sd.query_devices(self.device, "input")["default_samplerate"])
            self._stream = sd.InputStream(samplerate=self._rate, channels=1, dtype="float32", device=self.device, callback=self._callback)
        self._stream.start()

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
        with self._lock:
            audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype=np.float32)
            self._chunks = []
        if self._rate != RATE and len(audio):
            n = int(len(audio) * RATE / self._rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
        return audio


def save_wav(path: Path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return (data.astype(np.float32) / 32767).copy()


class Beeper:
    """短い合図音。PlaySound の非同期再生で、録音処理を止めない。"""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._dir = Path(tempfile.mkdtemp(prefix="koeshot_"))
        self.start_wav = self._make("start.wav", [(988, 0.05)])
        self.stop_wav = self._make("stop.wav", [(784, 0.04), (587, 0.05)])

    def _make(self, name: str, notes) -> str:
        rate = 22050
        frames = bytearray()
        for freq, dur in notes:
            n = int(rate * dur)
            for i in range(n):
                env = min(1.0, i / 200, (n - i) / 200)
                frames += struct.pack("<h", int(6000 * env * math.sin(2 * math.pi * freq * i / rate)))
        path = self._dir / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        return str(path)

    def _play(self, path: str) -> None:
        if self.enabled:
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)

    def start(self) -> None:
        self._play(self.start_wav)

    def stop(self) -> None:
        self._play(self.stop_wav)
