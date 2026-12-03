"""撮影・録音・保存・文字起こしの流れ（UI とは別スレッドで動く）。

UI へは post(kind, *args) で知らせる:
  ("status", 文字列) / ("flash", 文字列) / ("rec_start",) / ("rec_stop",)
  ("session", Session|None) / ("entry", Session, entry_id)
"""
from __future__ import annotations

import queue
import threading
import time
from datetime import datetime

from . import config
from .audio import RATE, Beeper, Recorder, resolve_device
from .capture import grab
from .hotkey import PushToTalkHotkey
from .session import Entry, Session
from .transcribe import Transcriber


class Controller:
    def __init__(self, cfg: dict, post):
        self.cfg = cfg
        self.post = post
        self.base = config.output_dir(cfg)
        self.session: Session | None = Session.latest_unsent(self.base)
        self._next_id = self.session.next_id() if self.session else 1
        self.recorder = Recorder(cfg.get("input_device"))
        self.beeper = Beeper(bool(cfg.get("beep", True)))
        self.events: queue.Queue = queue.Queue()
        self.save_q: queue.Queue = queue.Queue()
        self.recording = False
        self.rec_started = 0.0
        # 録音はファイルに保存しない。文字起こしに渡すあいだだけメモリに置き、成功したら捨てる
        # （失敗したものだけ、アプリを閉じるまで「再認識」用に残す）
        self._audio: dict[tuple[str, int], object] = {}
        self._audio_lock = threading.Lock()
        self.transcriber = Transcriber(cfg, lambda s: post("status", s), self._on_transcribed)
        self.hotkey = self._make_hotkey(cfg.get("hotkey") or "f9")

    def _make_hotkey(self, spec: str) -> PushToTalkHotkey:
        return PushToTalkHotkey(
            spec,
            lambda: self.events.put(("press", time.time())),
            lambda: self.events.put(("release", time.time())),
        )

    def set_hotkey(self, spec: str) -> None:
        """ホットキーをその場で差し替える。新しいキーで始められなければ元のキーに戻して例外を投げる。"""
        new = self._make_hotkey(spec)  # キー名がおかしければここで ValueError
        old_spec = self.cfg.get("hotkey") or "f9"
        self.hotkey.stop()
        try:
            new.start()
        except Exception:
            self.hotkey = self._make_hotkey(old_spec)
            self.hotkey.start()
            raise
        self.hotkey = new
        self.cfg["hotkey"] = spec

    def pause_hotkey(self) -> None:
        """設定画面でキーを入力してもらう間だけ、今のホットキーの握りつぶしを止める。"""
        self.hotkey.stop()

    def resume_hotkey(self) -> None:
        if not self.hotkey._thread_id:
            self.hotkey.start()

    def set_microphone(self, name) -> None:
        self.cfg["input_device"] = name or None
        self.recorder.device = resolve_device(name)

    def start(self) -> None:
        self.transcriber.start()
        threading.Thread(target=self._loop, name="controller", daemon=True).start()
        threading.Thread(target=self._save_loop, name="saver", daemon=True).start()
        self.hotkey.start()

    def stop(self) -> None:
        self.hotkey.stop()

    # ---- セッション ----
    def new_session(self) -> None:
        self.session = None
        self._next_id = 1
        self.post("session", None)

    def _ensure_session(self) -> Session:
        if self.session is None or self.session.sent_at:
            self.session = Session.create(self.base)
            self._next_id = 1
            self.post("session", self.session)
        return self.session

    # ---- 押す→離す ----
    def _loop(self) -> None:
        while True:
            ev, t = self.events.get()
            if ev == "press":
                try:
                    self._record(t)
                except Exception as e:
                    self.recording = False
                    self.post("rec_stop")
                    self.post("flash", f"⚠ 撮影に失敗しました: {e}")
                    print(f"[controller] {e!r}")

    def _record(self, t_press: float) -> None:
        # 押した瞬間を最優先で撮る
        shot = grab(self.cfg.get("capture_mode") or "window", self.cfg.get("capture_monitor") or "cursor")
        session = self._ensure_session()
        entry_id = self._next_id
        self._next_id += 1

        self.beeper.start()
        mic_ok = True
        try:
            self.recorder.start()
        except Exception as e:
            mic_ok = False
            self.post("flash", f"⚠ マイクを開けませんでした: {e}")
        self.recording = True
        self.rec_started = time.time()
        self.post("rec_start")

        max_sec = float(self.cfg.get("max_record_seconds", 180))
        while True:
            try:
                ev, _ = self.events.get(timeout=0.05)
            except queue.Empty:
                ev = None
            if ev == "release" or time.time() - self.rec_started > max_sec:
                break
        duration = time.time() - self.rec_started
        audio = self.recorder.stop() if mic_ok else None
        self.recording = False
        self.beeper.stop()
        self.post("rec_stop")
        self.save_q.put((session, entry_id, shot, audio, duration, t_press))

    def _save_loop(self) -> None:
        while True:
            session, eid, shot, audio, duration, t_press = self.save_q.get()
            try:
                stem = f"{eid:02d}"
                raw_name, img_name = f"raw/{stem}.png", f"{stem}.png"
                (session.path / "raw").mkdir(exist_ok=True)
                shot.image.save(session.path / raw_name, optimize=False, compress_level=3)
                shot.image.save(session.path / img_name, optimize=False, compress_level=3)
                has_voice = audio is not None and duration >= float(self.cfg.get("min_voice_seconds", 0.4)) and len(audio) > RATE * 0.25
                entry = Entry(
                    id=eid,
                    time=datetime.fromtimestamp(t_press).isoformat(timespec="seconds"),
                    title=shot.title,
                    process=shot.process,
                    image=img_name,
                    raw_image=raw_name,
                    duration=round(duration, 2),
                    size=list(shot.image.size),
                    status="transcribing" if has_voice else "no_voice",
                    scope=shot.scope,
                )
                session.add(entry)
                self.post("entry", session, eid)
                if has_voice:
                    with self._audio_lock:
                        self._audio[(str(session.path), eid)] = audio
                    self.transcriber.submit((session, eid), audio)
            except Exception as e:
                self.post("flash", f"⚠ 保存に失敗しました: {e}")
                print(f"[saver] {e!r}")

    def has_audio(self, session: Session, eid: int) -> bool:
        """「再認識」できる音声がメモリに残っているか（文字起こしに失敗した項目だけ、アプリを閉じるまで）。"""
        with self._audio_lock:
            return (str(session.path), eid) in self._audio

    def retranscribe(self, session: Session, eid: int) -> None:
        with self._audio_lock:
            audio = self._audio.get((str(session.path), eid))
        if audio is None or not session.get(eid):
            return
        session.update(eid, status="transcribing")
        self.post("entry", session, eid)
        self.transcriber.submit((session, eid), audio)

    def _on_transcribed(self, key, text: str, error: str | None) -> None:
        session, eid = key
        if error:
            session.update(eid, status="error")
        else:
            with self._audio_lock:
                self._audio.pop((str(session.path), eid), None)  # 文字起こしできたら音声は捨てる
            session.update(eid, text=text, status="done" if text else "no_voice")
        self.post("entry", session, eid)

    def forget_audio(self, session: Session, eid: int) -> None:
        with self._audio_lock:
            self._audio.pop((str(session.path), eid), None)
