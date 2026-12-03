"""マイク録音（押している間だけ）と合図音。録音はメモリ上だけで扱い、ファイルには保存しない。"""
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


def _wasapi() -> int | None:
    """WASAPI の番号。MME はデバイス名が31文字で切れるので、名前がそのまま出る WASAPI を優先して使う。"""
    try:
        for i, api in enumerate(sd.query_hostapis()):
            if "WASAPI" in api["name"]:
                return i
    except Exception:
        pass
    return None


def list_input_devices() -> list[str]:
    """設定画面に出すマイクの名前の一覧（同じマイクが重複しないよう WASAPI のものだけ）。"""
    api = _wasapi()
    names: list[str] = []
    for d in sd.query_devices():
        if d["max_input_channels"] > 0 and (api is None or d["hostapi"] == api) and d["name"] not in names:
            names.append(d["name"])
    return names


def resolve_device(spec):
    """設定の値（マイク名・名前の一部・番号・None）を sounddevice のデバイス番号にする。None は既定のマイク。"""
    if spec is None or spec == "":
        return None
    if isinstance(spec, int):
        return spec
    devices = list(enumerate(sd.query_devices()))
    api = _wasapi()
    want = str(spec).lower()
    for match in (lambda n: n.lower() == want, lambda n: want in n.lower()):  # 完全一致 → 部分一致
        found = [i for i, d in devices if d["max_input_channels"] > 0 and match(d["name"])]
        if found:
            preferred = [i for i in found if devices[i][1]["hostapi"] == api]
            return (preferred or found)[0]
    print(f"[audio] マイク '{spec}' が見つからないので既定のデバイスを使います")
    return None


def _level(mono: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
    return min(1.0, rms * 8)


class MicMonitor:
    """設定画面でマイクの入力レベルを見るためだけのもの。録音はせず、音量だけを測る。"""

    def __init__(self):
        self.level = 0.0
        self._stream: sd.InputStream | None = None

    def open(self, device) -> bool:
        self.close()
        try:
            self._stream = sd.InputStream(device=resolve_device(device), channels=1, dtype="float32", callback=self._callback)
            self._stream.start()
            return True
        except Exception as e:
            print(f"[audio] マイクを開けませんでした: {e!r}")
            self._stream = None
            return False

    def _callback(self, indata, frames, time_info, status):
        self.level = _level(indata[:, 0])

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self.level = 0.0


class Recorder:
    def __init__(self, device=None):
        self.device = resolve_device(device)
        self._chunks: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._rate = RATE
        self._lock = threading.Lock()
        self.level = 0.0  # 0..1 くらいの音量（オーバーレイ表示用）

    def _callback(self, indata, frames, time_info, status):
        mono = indata[:, 0].copy()
        with self._lock:
            self._chunks.append(mono)
        self.level = _level(mono)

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
