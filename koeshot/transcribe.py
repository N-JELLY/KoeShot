"""faster-whisper による音声認識（CPU）。モデル読み込みと認識は専用スレッドで順番に行う。"""
from __future__ import annotations

import queue
import sys
import threading
import types

import numpy as np

# 無音時に Whisper がよく出す幻覚フレーズ
_HALLUCINATIONS = {
    "ご視聴ありがとうございました", "ご視聴ありがとうございました。", "ありがとうございました。",
    "おやすみなさい。", "チャンネル登録お願いします", "字幕", "(字幕)",
}


def _stub_av() -> None:
    """faster-whisper は音声「ファイル」の読み込みにだけ PyAV（FFmpeg 同梱）を使う。

    KoeShot は録音データ（numpy 配列）を直接渡すので PyAV は不要。依存から外してあるので、
    faster-whisper の import だけが通るよう空のモジュールを置く。
    """
    if "av" in sys.modules:
        return
    try:
        import av  # noqa: F401
    except ImportError:
        sys.modules["av"] = types.ModuleType("av")


class Transcriber:
    """submit() された音声を順に文字起こしし、on_result(entry_id, text, error) を呼ぶ。"""

    def __init__(self, cfg: dict, on_status, on_result):
        self.cfg = cfg
        self.on_status = on_status
        self.on_result = on_result
        self.q: queue.Queue = queue.Queue()
        self.model = None
        self.model_name = "?"
        self.ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="transcriber", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, entry_id: int, audio: np.ndarray) -> None:
        self.q.put((entry_id, audio))

    def pending(self) -> int:
        return self.q.qsize()

    def _load(self) -> None:
        _stub_av()
        from faster_whisper import WhisperModel

        name = self.cfg.get("model") or "large-v3-turbo"
        # 既定 4 スレッド。全コアを使わないので、Unity などの作業の邪魔をしにくい
        threads = int(self.cfg.get("cpu_threads") or 4)
        self.on_status(f"音声認識モデルを読み込み中… ({name}。初回はダウンロードに数分かかります)")
        self.model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
        self.model_name = name

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _info = self.model.transcribe(
            audio,
            language=self.cfg.get("language") or None,
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt=self.cfg.get("vocabulary") or None,
            condition_on_previous_text=False,
        )
        sep = "" if (self.cfg.get("language") or "") in ("ja", "zh") else " "
        text = sep.join(s.text.strip() for s in segments).strip()
        if text in _HALLUCINATIONS:
            return ""
        return text

    def _run(self) -> None:
        try:
            self._load()
        except Exception as e:
            print(f"[transcribe] モデルの読み込みに失敗: {e!r}")
            self.on_status(f"⚠ 音声認識モデルを読み込めませんでした: {e}")
            return
        self.ready.set()
        self.on_status(f"準備完了（{self.model_name}）")
        while True:
            entry_id, audio = self.q.get()
            try:
                text = self.transcribe(audio)
                self.on_result(entry_id, text, None)
            except Exception as e:
                print(f"[transcribe] error: {e}")
                self.on_result(entry_id, "", str(e))
