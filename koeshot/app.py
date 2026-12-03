"""KoeShot 本体: ホットキー → 撮影＋録音 → 保存 → 文字起こし → 一覧 UI → まとめて AI へ。"""
from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from datetime import datetime
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from . import config
from .audio import RATE, Beeper, Recorder, load_wav, save_wav
from .capture import cursor_pos, enable_dpi_awareness, grab, list_monitors, render_strokes, stroke_width
from .hotkey import PushToTalkHotkey
from .session import Entry, Session
from .transcribe import Transcriber

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]

FONT = "Yu Gothic UI"
BG = "#f3f3f6"
CARD = "#ffffff"
BORDER = "#dedee6"
MUTED = "#6b6b76"
ACCENT = "#2f6fed"
DANGER = "#d23b3b"


# --------------------------------------------------------------------------
# 撮影・録音・保存の流れ（UI とは別スレッド）
# --------------------------------------------------------------------------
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
        self.transcriber = Transcriber(cfg, lambda s: post("status", s), self._on_transcribed)
        self.hotkey = PushToTalkHotkey(
            cfg.get("hotkey") or "f9",
            lambda: self.events.put(("press", time.time())),
            lambda: self.events.put(("release", time.time())),
        )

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
                audio_name = ""
                if audio is not None and len(audio):
                    audio_name = f"{stem}.wav"
                    save_wav(session.path / audio_name, audio)
                has_voice = audio is not None and duration >= float(self.cfg.get("min_voice_seconds", 0.4)) and len(audio) > RATE * 0.25
                entry = Entry(
                    id=eid,
                    time=datetime.fromtimestamp(t_press).isoformat(timespec="seconds"),
                    title=shot.title,
                    process=shot.process,
                    image=img_name,
                    raw_image=raw_name,
                    audio=audio_name,
                    duration=round(duration, 2),
                    size=list(shot.image.size),
                    status="transcribing" if has_voice else "no_voice",
                    scope=shot.scope,
                )
                session.add(entry)
                self.post("entry", session, eid)
                if has_voice:
                    self.transcriber.submit((session, eid), audio)
            except Exception as e:
                self.post("flash", f"⚠ 保存に失敗しました: {e}")
                print(f"[saver] {e!r}")

    def retranscribe(self, session: Session, eid: int) -> None:
        e = session.get(eid)
        if not e or not e.audio:
            return
        audio = load_wav(session.path / e.audio)
        session.update(eid, status="transcribing")
        self.post("entry", session, eid)
        self.transcriber.submit((session, eid), audio)

    def _on_transcribed(self, key, text: str, error: str | None) -> None:
        session, eid = key
        if error:
            session.update(eid, status="error")
        else:
            session.update(eid, text=text, status="done" if text else "no_voice")
        self.post("entry", session, eid)


# --------------------------------------------------------------------------
# 録音中にカーソルの横に出る小さな表示（フォーカスを奪わない・クリックを透過）
# --------------------------------------------------------------------------
class Overlay:
    GWL_EXSTYLE = -20
    WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_TOPMOST = 0x08000000, 0x80, 0x20, 0x80000, 0x8
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x10, 0x40

    def __init__(self, root: tk.Tk, scale: float):
        s = self.s = scale
        self.w, self.h = int(176 * s), int(42 * s)
        self.top = tk.Toplevel(root)
        self.top.title("KoeShot overlay")
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.92)
        self.top.geometry(f"{self.w}x{self.h}+-32000+-32000")
        cv = self.cv = tk.Canvas(self.top, width=self.w, height=self.h, bg="#1d1d22", highlightthickness=0, bd=0)
        cv.pack()
        self.dot = cv.create_oval(12 * s, 14 * s, 26 * s, 28 * s, fill="#ff3b3b", outline="")
        self.label = cv.create_text(36 * s, 15 * s, anchor="w", text="録音中", fill="white", font=(FONT, 10, "bold"))
        cv.create_rectangle(36 * s, 29 * s, 162 * s, 33 * s, fill="#3a3a44", outline="")
        self.bar = cv.create_rectangle(36 * s, 29 * s, 36 * s, 33 * s, fill="#4cd964", outline="")
        self.top.update_idletasks()
        self.hwnd = user32.GetAncestor(self.top.winfo_id(), 2) or self.top.winfo_id()
        ex = user32.GetWindowLongW(self.hwnd, self.GWL_EXSTYLE)
        user32.SetWindowLongW(self.hwnd, self.GWL_EXSTYLE, ex | self.WS_EX_NOACTIVATE | self.WS_EX_TOOLWINDOW | self.WS_EX_TRANSPARENT | self.WS_EX_LAYERED)
        self.visible = False
        self.hide()

    def show(self, x: int, y: int, elapsed: float, level: float) -> None:
        s = self.s
        self.cv.itemconfigure(self.label, text=f"録音中  {elapsed:4.1f}s")
        self.cv.itemconfigure(self.dot, fill="#ff3b3b" if int(elapsed * 2.5) % 2 == 0 else "#a32020")
        self.cv.coords(self.bar, 36 * s, 29 * s, 36 * s + 126 * s * min(1.0, level), 33 * s)
        flags = self.SWP_NOSIZE | self.SWP_NOACTIVATE | self.SWP_SHOWWINDOW
        user32.SetWindowPos(self.hwnd, self.HWND_TOPMOST, int(x + 22 * s), int(y + 26 * s), 0, 0, flags)
        self.visible = True

    def hide(self) -> None:
        user32.ShowWindow(self.hwnd, 0)  # SW_HIDE
        self.visible = False


# --------------------------------------------------------------------------
# スクショに手書きで線を書き込むウィンドウ
# --------------------------------------------------------------------------
class AnnotateWindow:
    COLORS = ("#ff2d2d", "#ffd60a", "#2f7bff", "#22c55e", "#ffffff", "#111111")
    WIDTHS = (("細", 0), ("中", 1), ("太", 2))
    DARK = "#232328"
    BTN = "#3a3a44"
    BTN_ON = "#5a5a68"

    def __init__(self, app: "App", session: Session, entry: Entry, number: int):
        self.app, self.session, self.eid = app, session, entry.id
        self.image_name = entry.image
        sc = self.sc = app.scale
        with Image.open(session.path / entry.raw_image) as im:
            self.raw = im.convert("RGB")
        W, H = self.raw.size

        top = self.top = tk.Toplevel(app.root)
        top.title(f"線を書き込む — #{number}")
        top.configure(bg=self.DARK)
        # メインウィンドウがいるモニターに収まる大きさで表示
        root_hwnd = user32.GetAncestor(app.root.winfo_id(), 2)
        from .capture import work_area_for_window

        l, t, r, b = work_area_for_window(root_hwnd)
        aw, ah = (r - l) * 0.92, (b - t) * 0.92 - 140 * sc
        self.k = min(1.0, aw / W, ah / H)
        dw, dh = max(1, int(W * self.k)), max(1, int(H * self.k))
        self.photo = ImageTk.PhotoImage(self.raw.resize((dw, dh), Image.LANCZOS))

        # ツールバー
        bar = tk.Frame(top, bg=self.DARK)
        bar.pack(fill="x", padx=int(10 * sc), pady=int(8 * sc))
        self.color = self.COLORS[0]
        self.level = 1
        self.swatches: dict[str, tk.Frame] = {}
        for c in self.COLORS:
            sw = tk.Frame(bar, bg=c, width=int(22 * sc), height=int(22 * sc), highlightthickness=int(2 * sc), cursor="hand2")
            sw.pack(side="left", padx=(0, int(5 * sc)))
            sw.bind("<Button-1>", lambda e, c=c: self._set_color(c))
            self.swatches[c] = sw
        tk.Frame(bar, bg=self.DARK, width=int(12 * sc)).pack(side="left")
        self.width_btns: dict[int, tk.Label] = {}
        for label, lv in self.WIDTHS:
            b_ = self._button(bar, label, lambda lv=lv: self._set_level(lv))
            b_.pack(side="left", padx=(0, 1))
            self.width_btns[lv] = b_
        tk.Frame(bar, bg=self.DARK, width=int(12 * sc)).pack(side="left")
        self._button(bar, "元に戻す", self.undo).pack(side="left", padx=(0, int(4 * sc)))
        self._button(bar, "全部消す", self.clear).pack(side="left")
        self._button(bar, "閉じる", self.close).pack(side="right")
        self.saved_label = tk.Label(bar, text="", font=(FONT, 9), fg="#9a9aa6", bg=self.DARK)
        self.saved_label.pack(side="right", padx=(0, int(10 * sc)))

        # 画像
        self.canvas = tk.Canvas(top, width=dw, height=dh, highlightthickness=0, bd=0, bg="black", cursor="pencil")
        self.canvas.pack(padx=int(10 * sc))
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        text = entry.text.strip() or "（音声なし）"
        tk.Label(top, text=f"指示: {text}", font=(FONT, 10), fg="#e8e8ee", bg=self.DARK, justify="left", anchor="w",
                 wraplength=dw).pack(fill="x", padx=int(10 * sc), pady=(int(6 * sc), 0))
        tk.Label(top, text="ドラッグで線を描く（自動で保存されます） ・ Ctrl+Z 元に戻す ・ Esc 閉じる", font=(FONT, 9),
                 fg="#9a9aa6", bg=self.DARK, anchor="w").pack(fill="x", padx=int(10 * sc), pady=(int(2 * sc), int(10 * sc)))

        self.strokes: list[dict] = [dict(s) for s in entry.strokes]
        self.items: list[list[int]] = [self._draw(s) for s in self.strokes]
        self.cur: dict | None = None
        self.cur_items: list[int] = []
        # オートセーブ: 描き終えて少し経ったら裏で保存。新しい保存が来たら古い保存は捨てる
        self._save_job: str | None = None
        self._save_lock = threading.Lock()
        self._version = 0
        self._set_color(self.color)
        self._set_level(self.level)

        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        top.bind("<Control-z>", lambda e: self.undo())
        top.bind("<Escape>", lambda e: self.close())
        top.protocol("WM_DELETE_WINDOW", self.close)

        top.update_idletasks()
        x = l + max(0, ((r - l) - top.winfo_reqwidth()) // 2)
        y = t + max(0, ((b - t) - top.winfo_reqheight()) // 2)
        top.geometry(f"+{x}+{y}")
        top.lift()
        top.focus_force()

    def _button(self, parent, text, cmd) -> tk.Label:
        b = tk.Label(parent, text=text, font=(FONT, 9), bg=self.BTN, fg="#f0f0f4", padx=int(10 * self.sc), pady=int(4 * self.sc), cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        return b

    def _set_color(self, c: str) -> None:
        self.color = c
        for col, sw in self.swatches.items():
            sw.configure(highlightbackground="#ffffff" if col == c else self.DARK, highlightcolor="#ffffff" if col == c else self.DARK)

    def _set_level(self, lv: int) -> None:
        self.level = lv
        for l_, b in self.width_btns.items():
            b.configure(bg=self.BTN_ON if l_ == lv else self.BTN)

    # ---- 描画 ----
    def _img_xy(self, e) -> list[int]:
        W, H = self.raw.size
        return [int(min(max(e.x / self.k, 0), W - 1)), int(min(max(e.y / self.k, 0), H - 1))]

    def _draw(self, s: dict) -> list[int]:
        pts = [(x * self.k, y * self.k) for x, y in s["points"]]
        w = max(1.0, s["width"] * self.k)
        r = w / 2
        x0, y0 = pts[0]
        ids = [self.canvas.create_oval(x0 - r, y0 - r, x0 + r, y0 + r, fill=s["color"], outline="")]
        if len(pts) >= 2:
            flat = [v for p in pts for v in p]
            ids.append(self.canvas.create_line(*flat, fill=s["color"], width=w, capstyle="round", joinstyle="round", smooth=True))
        return ids

    def _press(self, e) -> None:
        self.cur = {"color": self.color, "width": stroke_width(self.raw.size, self.level), "points": [self._img_xy(e)]}
        w = max(1.0, self.cur["width"] * self.k)
        r = w / 2
        self.cur_items = [self.canvas.create_oval(e.x - r, e.y - r, e.x + r, e.y + r, fill=self.color, outline="")]
        self._last = (e.x, e.y)

    def _move(self, e) -> None:
        if not self.cur:
            return
        if abs(e.x - self._last[0]) + abs(e.y - self._last[1]) < 2:
            return
        self._last = (e.x, e.y)
        self.cur["points"].append(self._img_xy(e))
        flat = [v for p in self.cur["points"] for v in (p[0] * self.k, p[1] * self.k)]
        if len(self.cur_items) == 1:
            w = max(1.0, self.cur["width"] * self.k)
            self.cur_items.append(self.canvas.create_line(*flat, fill=self.color, width=w, capstyle="round", joinstyle="round", smooth=True))
        else:
            self.canvas.coords(self.cur_items[1], *flat)

    def _release(self, e) -> None:
        if not self.cur:
            return
        self.strokes.append(self.cur)
        self.items.append(self.cur_items)
        self.cur, self.cur_items = None, []
        self._changed()

    def undo(self) -> None:
        if self.strokes:
            self.strokes.pop()
            for i in self.items.pop():
                self.canvas.delete(i)
            self._changed()

    def clear(self) -> None:
        if not self.strokes:
            return
        for ids in self.items:
            for i in ids:
                self.canvas.delete(i)
        self.strokes, self.items = [], []
        self._changed()

    # ---- オートセーブ ----
    def _changed(self) -> None:
        self.saved_label.configure(text="保存待ち…")
        if self._save_job:
            self.top.after_cancel(self._save_job)
        self._save_job = self.top.after(600, self._save_async)

    def _write(self, strokes: list[dict], version: int) -> None:
        """画像と strokes を保存する（別スレッドからも呼ぶ）。より新しい保存が控えていれば何もしない。"""
        with self._save_lock:
            if version != self._version or self.session.get(self.eid) is None:
                return
            img = render_strokes(self.raw, strokes)
            path = self.session.path / self.image_name
            tmp = path.with_name(path.stem + ".saving.png")
            img.save(tmp, optimize=False, compress_level=3)
            tmp.replace(path)
            self.session.update(self.eid, strokes=strokes)
        self.app.ui_q.put(("annotated", self.session, self.eid))

    def _save_async(self) -> None:
        self._save_job = None
        self._version += 1
        strokes, version = list(self.strokes), self._version
        threading.Thread(target=self._write, args=(strokes, version), daemon=True).start()

    def flush(self) -> None:
        """保存待ちがあれば今すぐ保存し、裏で保存中ならその完了を待つ。"""
        if self._save_job:
            self.top.after_cancel(self._save_job)
            self._save_job = None
            self._version += 1
            self._write(list(self.strokes), self._version)
        else:
            with self._save_lock:
                pass

    def close(self) -> None:
        self.flush()
        self.top.destroy()
        self.app.editors.pop(self.eid, None)


# --------------------------------------------------------------------------
# メインウィンドウ
# --------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk, cfg: dict):
        self.root = root
        self.cfg = cfg
        self.ui_q: queue.Queue = queue.Queue()
        self.ctrl = Controller(cfg, lambda *m: self.ui_q.put(m))
        self.scale = root.winfo_fpixels("1i") / 96
        self.cards: dict[int, dict] = {}
        self.model_status = "起動中…"
        self._flash_until = 0.0
        self._save_jobs: dict[int, str] = {}
        self.editors: dict[int, AnnotateWindow] = {}
        self._send_pending: Session | None = None

        root.title("KoeShot — 声でAIに修正指示")
        root.configure(bg=BG)
        root.geometry(f"{int(560 * self.scale)}x{int(760 * self.scale)}")
        root.minsize(int(420 * self.scale), int(420 * self.scale))
        self._build()
        self.overlay = Overlay(root, self.scale)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        try:
            self.ctrl.start()
        except Exception as e:
            messagebox.showerror("KoeShot", f"ホットキーを登録できませんでした。\n{e}")
        self.hint.configure(text=f"{self.ctrl.hotkey.label} を押しながら話す")
        self._render_session()
        root.after(40, self._poll)

    # ---- レイアウト ----
    def _build(self) -> None:
        s = self.scale
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", padx=int(14 * s), pady=(int(12 * s), int(6 * s)))
        self.hint = tk.Label(top, text="", font=(FONT, 15, "bold"), bg=BG, fg="#1d1d22", anchor="w")
        self.hint.pack(fill="x")
        tk.Label(
            top, bg=BG, fg=MUTED, anchor="w", justify="left", font=(FONT, 9),
            text="押した瞬間の画面を撮影し、押している間の声を文字起こしします。\n撮ったあとサムネイルをクリックすると線を書き込めます。最後に「まとめてAIに渡す」。",
        ).pack(fill="x", pady=(int(2 * s), int(8 * s)))

        # 撮影範囲（画面共有のように「ウィンドウ」か「画面全体」かを選ぶ）
        mode_row = tk.Frame(top, bg=BG)
        mode_row.pack(fill="x", pady=(0, int(8 * s)))
        tk.Label(mode_row, text="撮影範囲", font=(FONT, 9), bg=BG, fg=MUTED).pack(side="left", padx=(0, int(8 * s)))
        self.mode_buttons: dict[str, tk.Label] = {}
        for value, label in (("window", "アクティブウィンドウ"), ("screen", "画面全体")):
            b = tk.Label(mode_row, text=label, font=(FONT, 9), padx=int(12 * s), pady=int(4 * s), cursor="hand2")
            b.pack(side="left", padx=(0, 1))
            b.bind("<Button-1>", lambda e, v=value: self._set_mode(v))
            self.mode_buttons[value] = b
        self.monitor_choices: list[tuple[str, object]] = []
        self.monitor_var = tk.StringVar()
        self.monitor_box = ttk.Combobox(mode_row, textvariable=self.monitor_var, state="readonly", font=(FONT, 9), width=24)
        self.monitor_box.bind("<<ComboboxSelected>>", lambda e: self._on_monitor_selected())
        self.monitor_box.bind("<Button-1>", lambda e: self._refresh_monitors(), add="+")
        self._refresh_monitors()
        self._set_mode(self.cfg.get("capture_mode") or "window", save=False)

        row = tk.Frame(top, bg=BG)
        row.pack(fill="x")
        self.status = tk.Label(row, text="", font=(FONT, 9), bg=BG, fg=MUTED, anchor="w")
        self.status.pack(side="left")
        self.session_label = tk.Label(row, text="", font=(FONT, 9), bg=BG, fg=MUTED, anchor="e")
        self.session_label.pack(side="right")

        # 一覧（スクロール）
        wrap = tk.Frame(self.root, bg=BG)
        wrap.pack(fill="both", expand=True, padx=int(8 * s))
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.list_frame = tk.Frame(self.canvas, bg=BG)
        self._list_win = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")
        self.list_frame.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._list_win, width=e.width))
        self.root.bind_all("<MouseWheel>", self._on_wheel)
        self.empty = tk.Label(
            self.list_frame, bg=BG, fg=MUTED, font=(FONT, 10), justify="center",
            text="まだ指摘はありません。\n\n直したい画面を出して、\nホットキーを押しながら話してみてください。\n撮ったあと、サムネイルをクリックすると\n手書きで線を書き込めます。",
        )

        # 下のボタン
        bottom = tk.Frame(self.root, bg=BG)
        bottom.pack(fill="x", padx=int(14 * s), pady=int(10 * s))
        self.send_btn = tk.Button(
            bottom, text="まとめてAIに渡す（プロンプトをコピー）", command=self._send,
            font=(FONT, 11, "bold"), bg=ACCENT, fg="white", activebackground="#2459c4", activeforeground="white",
            relief="flat", bd=0, padx=int(12 * s), pady=int(8 * s), cursor="hand2",
        )
        self.send_btn.pack(fill="x")
        links = tk.Frame(bottom, bg=BG)
        links.pack(fill="x", pady=(int(8 * s), 0))
        for text, cmd in (
            ("テキストだけコピー", self._copy_plain),
            ("フォルダを開く", self._open_folder),
            ("新しいセッション", self._new_session),
            ("設定", self._open_config),
        ):
            b = tk.Button(links, text=text, command=cmd, font=(FONT, 9), relief="flat", bd=0, bg="#e4e4ea",
                          activebackground="#d6d6de", padx=int(10 * s), pady=int(4 * s), cursor="hand2")
            b.pack(side="left", padx=(0, int(6 * s)))

    # ---- 撮影範囲 ----
    def _set_mode(self, mode: str, save: bool = True) -> None:
        mode = mode if mode in self.mode_buttons else "window"
        for value, b in self.mode_buttons.items():
            on = value == mode
            b.configure(bg=ACCENT if on else "#e4e4ea", fg="white" if on else "#1d1d22")
        if mode == "screen":
            self.monitor_box.pack(side="left", padx=(int(8 * self.scale), 0))
        else:
            self.monitor_box.pack_forget()
        self.cfg["capture_mode"] = mode
        if save:
            config.save(self.cfg)

    def _refresh_monitors(self) -> None:
        choices: list[tuple[str, object]] = [("カーソルのある画面", "cursor")]
        try:
            choices += [(m["label"], m["index"]) for m in list_monitors()]
        except Exception as e:
            print(f"[monitors] {e!r}")
        choices.append(("すべてのモニター", "all"))
        self.monitor_choices = choices
        self.monitor_box.configure(values=[c[0] for c in choices])
        current = self.cfg.get("capture_monitor", "cursor")
        label = next((c[0] for c in choices if str(c[1]) == str(current)), choices[0][0])
        self.monitor_var.set(label)

    def _on_monitor_selected(self) -> None:
        label = self.monitor_var.get()
        value = next((c[1] for c in self.monitor_choices if c[0] == label), "cursor")
        self.cfg["capture_monitor"] = value
        config.save(self.cfg)
        self.monitor_box.selection_clear()

    def _on_wheel(self, e) -> str | None:
        top, bottom = self.canvas.yview()
        if top <= 0 and bottom >= 1:
            return None
        self.canvas.yview_scroll(int(-e.delta / 120) * 3, "units")
        return "break"

    # ---- セッション表示 ----
    def _render_session(self) -> None:
        for c in self.cards.values():
            c["frame"].destroy()
        self.cards.clear()
        s = self.ctrl.session
        if s:
            with s.lock:
                for e in s.entries:
                    self._add_card(s, e)
        self._refresh_meta()

    def _refresh_meta(self) -> None:
        s = self.ctrl.session
        n = len(s.entries) if s else 0
        if n == 0:
            self.empty.pack(pady=int(60 * self.scale))
        else:
            self.empty.pack_forget()
        for i, eid in enumerate(sorted(self.cards), 1):
            self.cards[eid]["num"].configure(text=f"#{i}")
        if s:
            tail = "（AIに渡し済み・次の撮影から新しいセッション）" if s.sent_at else ""
            self.session_label.configure(text=f"{s.path.name} · {n}件{tail}")
        else:
            self.session_label.configure(text="新しいセッション")
        self.send_btn.configure(state="normal" if n else "disabled", bg=ACCENT if n else "#9db6ee")
        if s and self._send_pending is s:
            self.send_btn.configure(text=f"文字起こし完了を待って自動でコピー（残り{s.busy_count()}件）· 押すと今すぐ", bg="#5b84d8")
        else:
            self.send_btn.configure(text="まとめてAIに渡す（プロンプトをコピー）")

    def _thumb(self, s: Session, e: Entry) -> ImageTk.PhotoImage | None:
        try:
            with Image.open(s.path / e.image) as im:
                im = im.convert("RGB")
                im.thumbnail((int(150 * self.scale), int(110 * self.scale)), Image.LANCZOS)
                return ImageTk.PhotoImage(im)
        except Exception:
            return None

    def _add_card(self, s: Session, e: Entry) -> None:
        sc = self.scale
        f = tk.Frame(self.list_frame, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        f.pack(fill="x", padx=int(6 * sc), pady=int(4 * sc))
        left = tk.Frame(f, bg=CARD)
        left.grid(row=0, column=0, rowspan=2, padx=int(8 * sc), pady=int(8 * sc), sticky="n")
        thumb = self._thumb(s, e)
        img = tk.Label(left, image=thumb, bg=CARD, cursor="hand2", text="" if thumb else "(画像なし)")
        img.image = thumb
        if thumb:  # 縦長・横長が混ざっても本文の位置がそろうよう、枠の大きさを固定
            img.configure(width=int(150 * sc), height=int(110 * sc))
        img.pack()
        pen = tk.Label(left, text="", font=(FONT, 9), fg=ACCENT, bg=CARD, cursor="hand2")
        pen.pack(pady=(int(3 * sc), 0))
        for w in (img, pen):
            w.bind("<Button-1>", lambda ev, eid=e.id: self._open_editor(eid))

        head = tk.Frame(f, bg=CARD)
        head.grid(row=0, column=1, sticky="ew", padx=(0, int(8 * sc)), pady=(int(8 * sc), int(3 * sc)))
        num = tk.Label(head, text="#", font=(FONT, 11, "bold"), bg=CARD)
        num.pack(side="left")
        # 右側（削除・再認識・状態）を先に pack して、幅が足りないときは説明文の方を削る
        delete = tk.Label(head, text="削除", font=(FONT, 9), fg=DANGER, bg=CARD, cursor="hand2")
        delete.pack(side="right")
        delete.bind("<Button-1>", lambda ev, eid=e.id: self._delete(eid))
        state = tk.Label(head, text="", font=(FONT, 9), bg=CARD)
        state.pack(side="right", padx=(0, int(10 * sc)))
        retry = tk.Label(head, text="再認識", font=(FONT, 9), fg=ACCENT, bg=CARD, cursor="hand2")
        retry.bind("<Button-1>", lambda ev, eid=e.id: self.ctrl.retranscribe(s, eid))
        app = e.process.removesuffix(".exe") if e.process else ""
        title = e.title if len(e.title) <= 22 else e.title[:21] + "…"
        meta = f"{e.time[11:19]}  {app}" + (f" — {title}" if title and title.lower() != app.lower() else "")
        tk.Label(head, text=meta, font=(FONT, 9), fg=MUTED, bg=CARD, anchor="w").pack(side="left", fill="x", expand=True, padx=(int(6 * sc), 0))

        txt = tk.Text(f, height=3, wrap="char", font=(FONT, 10), relief="flat", bg="#f5f5f8", padx=int(6 * sc), pady=int(4 * sc),
                      highlightthickness=1, highlightbackground="#ececf1", highlightcolor=ACCENT)
        txt.grid(row=1, column=1, sticky="nsew", padx=(0, int(8 * sc)), pady=(0, int(8 * sc)))
        txt.bind("<KeyRelease>", lambda ev, eid=e.id: self._schedule_text_save(eid))
        txt.bind("<<Paste>>", lambda ev, eid=e.id: self.root.after(10, lambda: self._schedule_text_save(eid)))
        f.columnconfigure(1, weight=1)
        self.cards[e.id] = {"frame": f, "num": num, "state": state, "text": txt, "retry": retry, "has_audio": bool(e.audio),
                            "img": img, "pen": pen}
        self._update_card(s, e)

    def _open_editor(self, eid: int) -> None:
        s = self.ctrl.session
        e = s.get(eid) if s else None
        if not e:
            return
        ed = self.editors.get(eid)
        if ed and ed.top.winfo_exists():
            ed.top.lift()
            ed.top.focus_force()
            return
        number = sorted(self.cards).index(eid) + 1 if eid in self.cards else eid
        self.editors[eid] = AnnotateWindow(self, s, e, number)

    def on_annotated(self, s: Session, eid: int) -> None:
        ed = self.editors.get(eid)
        if ed and ed.top.winfo_exists() and not ed._save_job:
            ed.saved_label.configure(text="保存しました ✓")
        c, e = self.cards.get(eid), s.get(eid)
        if not c or not e or s is not self.ctrl.session:
            return
        thumb = self._thumb(s, e)
        c["img"].configure(image=thumb)
        c["img"].image = thumb
        self._update_card(s, e)

    def _update_card(self, s: Session, e: Entry) -> None:
        c = self.cards.get(e.id)
        if not c:
            return
        txt: tk.Text = c["text"]
        labels = {
            "transcribing": ("文字起こし中…", ACCENT),
            "recording": ("保存中…", MUTED),
            "no_voice": ("音声なし", MUTED),
            "error": ("⚠ 認識に失敗", DANGER),
            "done": ("", MUTED),
        }
        label, color = labels.get(e.status, ("", MUTED))
        c["state"].configure(text=label, fg=color)
        c["pen"].configure(text=f"✎ 書き込みあり（{len(e.strokes)}本）" if e.strokes else "✎ 線を書き込む")
        if c["has_audio"] and e.status in ("done", "no_voice", "error"):
            c["retry"].pack(side="right", padx=(0, int(10 * self.scale)), before=c["state"])
        else:
            c["retry"].pack_forget()
        busy = e.status in ("transcribing", "recording")
        txt.configure(state="normal")
        if busy:
            txt.delete("1.0", "end")
            txt.insert("1.0", "…")
            txt.configure(state="disabled", fg=MUTED)
        else:
            current = txt.get("1.0", "end-1c")
            if current != e.text and self.root.focus_get() is not txt:
                txt.delete("1.0", "end")
                txt.insert("1.0", e.text)
            txt.configure(fg="#1d1d22")

    def _schedule_text_save(self, eid: int) -> None:
        if eid in self._save_jobs:
            self.root.after_cancel(self._save_jobs[eid])
        self._save_jobs[eid] = self.root.after(400, lambda: self._save_text(eid))

    def _save_text(self, eid: int) -> None:
        self._save_jobs.pop(eid, None)
        s, c = self.ctrl.session, self.cards.get(eid)
        if not s or not c or str(c["text"].cget("state")) == "disabled":
            return
        text = c["text"].get("1.0", "end-1c")
        e = s.get(eid)
        if e and e.text != text:
            s.update(eid, text=text, status="done" if text.strip() else e.status)
            self._update_card(s, s.get(eid))

    def _flush_text_saves(self) -> None:
        """入力途中の文字と、書き込み画面の保存待ちを今すぐ確定させる。"""
        for eid in list(self._save_jobs):
            self.root.after_cancel(self._save_jobs[eid])
            self._save_text(eid)
        for ed in list(self.editors.values()):
            if ed.top.winfo_exists():
                ed.flush()

    # ---- イベント処理 ----
    def _poll(self) -> None:
        try:
            while True:
                msg = self.ui_q.get_nowait()
                self._handle(*msg)
        except queue.Empty:
            pass
        if self.ctrl.recording:
            x, y = cursor_pos()
            self.overlay.show(x, y, time.time() - self.ctrl.rec_started, self.ctrl.recorder.level)
        elif self.overlay.visible:
            self.overlay.hide()
        if self._flash_until and time.time() > self._flash_until:
            self._flash_until = 0
            self.status.configure(text=self.model_status, fg=MUTED)
        self.root.after(40, self._poll)

    def _handle(self, kind: str, *args) -> None:
        if kind == "status":
            self.model_status = args[0]
            if not self._flash_until:
                self.status.configure(text=self.model_status, fg=DANGER if self.model_status.startswith("⚠") else MUTED)
        elif kind == "flash":
            self._flash(args[0])
        elif kind == "rec_start":
            pass
        elif kind == "rec_stop":
            self.overlay.hide()
        elif kind == "session":
            self._send_pending = None
            self._render_session()
        elif kind == "annotated":
            self.on_annotated(*args)
        elif kind == "entry":
            s, eid = args
            if s is not self.ctrl.session:
                return
            e = s.get(eid)
            if not e:
                return
            if eid in self.cards:
                self._update_card(s, e)
            else:
                self._add_card(s, e)
                self.root.after(50, lambda: self.canvas.yview_moveto(1.0))
            self._refresh_meta()
            # 「まとめてAIに渡す」が文字起こし待ちなら、終わった時点で自動で渡す
            if self._send_pending is s and s.busy_count() == 0:
                self._do_send(s, auto=True)

    def _flash(self, text: str, seconds: float = 4.0) -> None:
        self._flash_until = time.time() + seconds
        self.status.configure(text=text, fg=DANGER if text.startswith("⚠") else "#1f8a3b")

    # ---- ボタン ----
    def _delete(self, eid: int) -> None:
        s = self.ctrl.session
        if not s:
            return
        ed = self.editors.pop(eid, None)
        if ed and ed.top.winfo_exists():
            ed.top.destroy()
        s.remove(eid)
        c = self.cards.pop(eid, None)
        if c:
            c["frame"].destroy()
        self._refresh_meta()
        if self._send_pending is s and s.entries and s.busy_count() == 0:
            self._do_send(s, auto=True)

    def _send(self) -> None:
        s = self.ctrl.session
        if not s or not s.entries:
            return
        self._flush_text_saves()
        if s.busy_count() and self._send_pending is not s:
            # 文字起こしが残っていたら、終わったときに自動で渡す（もう一度押せば今すぐ渡す）
            self._send_pending = s
            self._refresh_meta()
            self._flash("文字起こしが終わったら自動でコピーします", 5)
            return
        self._do_send(s)

    def _do_send(self, s: Session, auto: bool = False) -> None:
        self._send_pending = None
        self._flush_text_saves()
        md = s.write_feedback()
        self._copy(s.prompt_text())
        s.mark_sent()
        self._refresh_meta()
        self._flash(f"{'文字起こしが終わったので' if auto else ''}コピーしました。Claude Code などに貼り付けてください → {md.name}", 10)
        if auto and self.cfg.get("beep", True):
            import winsound

            winsound.MessageBeep(winsound.MB_ICONASTERISK)

    def _copy_plain(self) -> None:
        s = self.ctrl.session
        if not s or not s.entries:
            return
        self._flush_text_saves()
        s.write_feedback()
        self._copy(s.plain_text())
        self._flash("指示テキストをコピーしました（画像は「フォルダを開く」からドラッグ）", 6)

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()

    def _open_folder(self) -> None:
        s = self.ctrl.session
        os.startfile(s.path if s else self.ctrl.base)

    def _new_session(self) -> None:
        s = self.ctrl.session
        if s and s.entries and not s.sent_at:
            if not messagebox.askyesno("KoeShot", "今のセッションはまだAIに渡していません。\n新しいセッションを始めますか？（今の分はフォルダに残ります）"):
                return
        self._flush_text_saves()
        self.ctrl.new_session()

    def _open_config(self) -> None:
        os.startfile(config.CONFIG_PATH)
        self._flash("config.json を保存したら KoeShot を再起動すると反映されます", 6)

    def _on_close(self) -> None:
        self._flush_text_saves()
        s = self.ctrl.session
        if s and s.busy_count():
            if not messagebox.askyesno("KoeShot", "文字起こし中の項目があります。終了しますか？\n（音声は保存されているので、次回「再認識」できます）"):
                return
        self.ctrl.stop()
        self.root.destroy()


def _single_instance() -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    global _MUTEX
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\KoeShot_single_instance")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main() -> None:
    if sys.stdout is None:  # pythonw で起動したときはログをファイルへ
        log = open(config.APP_DIR / "koeshot.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 起動 =====")
    enable_dpi_awareness()
    if not _single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("KoeShot", "KoeShot はすでに起動しています。")
        return
    cfg = config.load()
    root = tk.Tk()
    App(root, cfg)
    root.mainloop()


if __name__ == "__main__":
    main()
