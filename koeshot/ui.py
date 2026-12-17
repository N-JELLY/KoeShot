"""KoeShot の画面（CustomTkinter）。色は theme.py のテーマから取る。

メインウィンドウ（App）、スクショへの書き込み画面（AnnotateWindow）、録音中の小さな表示（Overlay）。
撮影・録音・文字起こしの処理は controller.py にあり、ここは表示と操作だけを受け持つ。
"""
from __future__ import annotations

import ctypes
import functools
import math
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
import unicodedata
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageTk

from . import config, theme
from .capture import (
    cursor_pos,
    list_monitors,
    render_strokes,
    stroke_width,
    work_area_for_window,
)
from .controller import Controller
from .session import Entry, Session
from .theme import T

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]

ASSETS = Path(__file__).resolve().parent / "assets"
ICON_ICO = ASSETS / "icon.ico"
ICON_PNG = ASSETS / "icon.png"

UI_FONT = "Yu Gothic UI"
DISPLAY_FONT = "Segoe UI Variable Display"
NUM_FONT = "Segoe UI Variable Text"

# Segoe Fluent Icons / Segoe MDL2 Assets のグリフ
G = {
    "send": "\uE724", "copy": "\uE8C8", "folder": "\uE8B7", "add": "\uE710", "settings": "\uE713",
    "delete": "\uE74D", "refresh": "\uE72C", "edit": "\uE70F", "undo": "\uE7A7", "erase": "\uE75C",
    "close": "\uE711", "check": "\uE73E", "package": "\uE7B8",
}
_ICON_FONT_FILES = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / n for n in ("SegoeIcons.ttf", "segmdl2.ttf")]

# 録音中の表示はテーマによらず、画面の上で目立つ暗い色にする
OVERLAY = {"bg": "#1c1c1f", "border": "#3a3a40", "text": "#ececee", "muted": "#9a9aa0", "bar": "#d6d6da", "rec": "#ff4b4b", "rec_off": "#8f2a2a"}

ENTRY_STATES = {  # 状態 → (文言, 色キー)
    "transcribing": ("文字起こし中…", "ACCENT_SOFT"),
    "recording": ("保存中…", "MUTED"),
    "no_voice": ("音声なし", "SUBTLE"),
    "error": ("認識に失敗", "DANGER"),
}


@functools.lru_cache(maxsize=256)
def glyph(name: str, size: int, color: str) -> ctk.CTkImage | None:
    """アイコン用フォントの1文字を画像にする（ボタンに文字と並べて置くため）。"""
    path = next((p for p in _ICON_FONT_FILES if p.exists()), None)
    if path is None:
        return None
    px = size * 4
    font = ImageFont.truetype(str(path), int(px * 0.86))
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    l, t, r, b = d.textbbox((0, 0), G[name], font=font)
    d.text(((px - (r - l)) / 2 - l, (px - (b - t)) / 2 - t), G[name], font=font, fill=color)
    return ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))


def rounded(img: Image.Image, radius: int) -> Image.Image:
    """画像の角を丸める（なめらかにするため大きく描いて縮小したマスクを使う）。"""
    img = img.convert("RGBA")
    k = 4
    mask = Image.new("L", (img.width * k, img.height * k), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width * k - 1, img.height * k - 1), radius=radius * k, fill=255)
    img.putalpha(mask.resize(img.size, Image.LANCZOS))
    return img


def style_titlebar(win: tk.Misc) -> None:
    """Windows 11 のタイトルバーを背景と同じ色にして一体感を出す（Windows 10 では色は変わらない）。"""
    try:
        hwnd = user32.GetAncestor(win.winfo_id(), 2)
        dark = ctypes.c_int(1 if T["mode"] == "dark" else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        for attr, color in ((35, T["BG"]), (36, T["TEXT"]), (34, T["BG"])):  # キャプション色・文字色・枠色
            v = ctypes.c_uint(int(color[1:3], 16) | int(color[3:5], 16) << 8 | int(color[5:7], 16) << 16)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)
    except Exception:
        pass


def create_root(theme_name: str | None = None) -> ctk.CTk:
    theme.apply(theme_name)
    ctk.set_appearance_mode(T["mode"])
    try:  # タスクバーで Python ではなく KoeShot のアイコンとして表示させる
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NJelly.KoeShot")
    except Exception:
        pass
    root = ctk.CTk(fg_color=T["BG"])
    try:
        root.iconbitmap(default=str(ICON_ICO))
    except Exception as e:
        print(f"[ui] アイコンを設定できませんでした: {e!r}")
    return root


def _clip(text: str, width: int) -> str:
    """表示幅（全角=2、半角=1）が width を超えないよう末尾を「…」で切る。"""
    out, w = "", 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if w + cw > width - 1:
            return out + "…"
        out += ch
        w += cw
    return text


def _round_rect(cv: tk.Canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=16, **kw)


def hline(master) -> tk.Frame:
    # CTkFrame は高さ 1px だと描かれないことがあるので、素の Tk のフレームで線を引く
    return tk.Frame(master, height=1, bg=T["BORDER"], bd=0, highlightthickness=0)


# --------------------------------------------------------------------------
# 録音中にカーソルの横に出る小さな表示（フォーカスを奪わない・クリックを透過）
# --------------------------------------------------------------------------
class Overlay:
    GWL_EXSTYLE = -20
    WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT, WS_EX_LAYERED = 0x08000000, 0x80, 0x20, 0x80000
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x10, 0x40
    KEY = "#010203"  # 透過させる色（角の外側）
    BARS = (0.45, 0.7, 1.0, 0.8, 0.55, 0.85, 0.5)

    def __init__(self, root: tk.Misc, scale: float):
        s = self.s = scale
        self.w, self.h = int(190 * s), int(40 * s)
        self.top = tk.Toplevel(root)
        self.top.title("KoeShot overlay")
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.96)
        self.top.attributes("-transparentcolor", self.KEY)
        self.top.geometry(f"{self.w}x{self.h}+-32000+-32000")
        cv = self.cv = tk.Canvas(self.top, width=self.w, height=self.h, bg=self.KEY, highlightthickness=0, bd=0)
        cv.pack()
        _round_rect(cv, 1, 1, self.w - 2, self.h - 2, 8 * s, fill=OVERLAY["bg"], outline=OVERLAY["border"], width=max(1, round(s)))
        cy = self.h / 2
        self.dot = cv.create_oval(14 * s, cy - 5 * s, 24 * s, cy + 5 * s, fill=OVERLAY["rec"], outline="")
        cv.create_text(34 * s, cy, anchor="w", text="録音中", fill=OVERLAY["text"], font=(UI_FONT, 10, "bold"))
        self.time = cv.create_text(88 * s, cy, anchor="w", text="0.0s", fill=OVERLAY["muted"], font=(NUM_FONT, 10))
        self.bars = []
        x = 128 * s
        for _ in self.BARS:
            self.bars.append(cv.create_rectangle(x, cy - 2 * s, x + 3 * s, cy + 2 * s, fill=OVERLAY["bar"], outline=""))
            x += 7 * s
        self.top.update_idletasks()
        self.hwnd = user32.GetAncestor(self.top.winfo_id(), 2) or self.top.winfo_id()
        ex = user32.GetWindowLongW(self.hwnd, self.GWL_EXSTYLE)
        user32.SetWindowLongW(self.hwnd, self.GWL_EXSTYLE, ex | self.WS_EX_NOACTIVATE | self.WS_EX_TOOLWINDOW | self.WS_EX_TRANSPARENT | self.WS_EX_LAYERED)
        self.visible = False
        self.hide()

    def show(self, x: int, y: int, elapsed: float, level: float) -> None:
        s, cy = self.s, self.h / 2
        self.cv.itemconfigure(self.time, text=f"{elapsed:4.1f}s")
        self.cv.itemconfigure(self.dot, fill=OVERLAY["rec"] if int(elapsed * 2) % 2 == 0 else OVERLAY["rec_off"])
        lv = min(1.0, level * 1.3)
        for i, (bar, k) in enumerate(zip(self.bars, self.BARS)):
            wobble = 0.75 + 0.25 * math.sin(elapsed * 11 + i * 1.7)
            h = max(1.5, 12 * s * lv * k * wobble)
            x1 = 128 * s + i * 7 * s
            self.cv.coords(bar, x1, cy - h, x1 + 3 * s, cy + h)
        flags = self.SWP_NOSIZE | self.SWP_NOACTIVATE | self.SWP_SHOWWINDOW
        user32.SetWindowPos(self.hwnd, self.HWND_TOPMOST, int(x + 20 * s), int(y + 24 * s), 0, 0, flags)
        self.visible = True

    def hide(self) -> None:
        user32.ShowWindow(self.hwnd, 0)  # SW_HIDE
        self.visible = False


# --------------------------------------------------------------------------
# スクショに手書きで線を書き込むウィンドウ
# --------------------------------------------------------------------------
class AnnotateWindow:
    COLORS = ("#e5372b", "#f2c200", "#2f6fdf", "#1f9d55", "#ffffff", "#111111")
    WIDTHS = ("細", "中", "太")

    def __init__(self, app: "App", session: Session, entry: Entry, number: int):
        self.app, self.session, self.eid = app, session, entry.id
        self.image_name = entry.image
        sc = self.sc = app.scale
        with Image.open(session.path / entry.raw_image) as im:
            self.raw = im.convert("RGB")
        W, H = self.raw.size

        top = self.top = ctk.CTkToplevel(app.root, fg_color=T["BG"])
        try:
            top.iconbitmap(str(ICON_ICO))
        except Exception:
            pass
        top.title(f"線を書き込む — #{number}")
        root_hwnd = user32.GetAncestor(app.root.winfo_id(), 2)
        l, t, r, b = work_area_for_window(root_hwnd)
        aw, ah = (r - l) * 0.92, (b - t) * 0.9 - 170 * sc
        self.k = min(1.0, aw / W, ah / H)
        dw, dh = max(1, int(W * self.k)), max(1, int(H * self.k))
        self.photo = ImageTk.PhotoImage(self.raw.resize((dw, dh), Image.LANCZOS))
        F = app.F

        # ツールバー
        bar = ctk.CTkFrame(top, fg_color=T["SURFACE"], corner_radius=0)
        bar.pack(fill="x")
        row = ctk.CTkFrame(bar, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=8)
        hline(top).pack(fill="x")
        self.color = self.COLORS[0]
        self.level = 1
        self.swatches: dict[str, ctk.CTkButton] = {}
        for c in self.COLORS:
            sw = ctk.CTkButton(row, text="", width=22, height=22, corner_radius=11, fg_color=c, hover_color=c,
                               border_width=2, border_color=T["SURFACE"], command=lambda c=c: self._set_color(c))
            sw.pack(side="left", padx=(0, 5))
            self.swatches[c] = sw
        self.width_seg = ctk.CTkSegmentedButton(
            row, values=list(self.WIDTHS), height=28, corner_radius=6, font=F["small"],
            fg_color=T["SEG"], selected_color=T["SEG_ON"], selected_hover_color=T["SEG_ON"],
            unselected_color=T["SEG"], unselected_hover_color=T["HOVER"], text_color=T["TEXT"],
            command=lambda v: self._set_level(self.WIDTHS.index(v)),
        )
        self.width_seg.pack(side="left", padx=(10, 10))
        app.text_button(row, "元に戻す", "undo", self.undo).pack(side="left")
        app.text_button(row, "全部消す", "erase", self.clear).pack(side="left", padx=(2, 0))
        ctk.CTkButton(row, text="閉じる", width=70, height=28, corner_radius=6, font=F["small"], fg_color="transparent",
                      hover_color=T["HOVER"], border_width=1, border_color=T["BORDER"], text_color=T["TEXT"],
                      command=self.close).pack(side="right")
        self.saved_label = ctk.CTkLabel(row, text="", font=F["small"], text_color=T["MUTED"])
        self.saved_label.pack(side="right", padx=(0, 12))

        # 画像
        self.canvas = tk.Canvas(top, width=dw, height=dh, highlightthickness=1, highlightbackground=T["BORDER"], bd=0,
                                bg="#000000", cursor="pencil")
        self.canvas.pack(padx=14, pady=(12, 0))
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")

        # 指示
        info = ctk.CTkFrame(top, fg_color="transparent")
        info.pack(fill="x", padx=16, pady=(10, 2))
        ctk.CTkLabel(info, text="指示", font=F["small_bold"], text_color=T["MUTED"], width=0).pack(side="left", anchor="n", padx=(0, 10))
        ctk.CTkLabel(info, text=entry.text.strip() or "（音声なし）", font=F["body"], text_color=T["TEXT"], justify="left",
                     anchor="w", wraplength=max(200, int(dw / sc) - 60)).pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(top, text="ドラッグで線を描く（自動で保存）　Ctrl+Z 元に戻す　Esc 閉じる",
                     font=F["small"], text_color=T["SUBTLE"]).pack(anchor="w", padx=16, pady=(0, 10))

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
        tk.Wm.wm_geometry(top, f"+{x}+{y}")
        top.after(80, lambda: (top.lift(), top.focus_force(), style_titlebar(top)))

    def _set_color(self, c: str) -> None:
        self.color = c
        for col, sw in self.swatches.items():
            sw.configure(border_color=T["TEXT"] if col == c else T["SURFACE"])

    def _set_level(self, lv: int) -> None:
        self.level = lv
        self.width_seg.set(self.WIDTHS[lv])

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
        self.saved_label.configure(text="保存待ち…", text_color=T["MUTED"])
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
    THUMB = (124, 78)  # サムネイルの枠（論理ピクセル）

    def __init__(self, root: ctk.CTk, cfg: dict):
        self.root = root
        self.cfg = cfg
        self.ui_q: queue.Queue = queue.Queue()
        self.ctrl = Controller(cfg, lambda *m: self.ui_q.put(m))
        self.scale = root.winfo_fpixels("1i") / 96
        self.cards: dict[int, dict] = {}
        self.editors: dict[int, AnnotateWindow] = {}
        self.model_status = "起動中…"
        self._flash_until = 0.0
        self._toast_kind = ""
        self._save_jobs: dict[int, str] = {}
        self._send_pending: Session | None = None
        self.settings_win = None
        self.restart_requested = False
        # 再起動しないと反映されない設定の、起動したときの値（設定画面が「再起動で反映」を出すのに使う）
        self.boot = {k: cfg.get(k) for k in ("model", "cpu_threads", "theme")}
        self.F = {
            "logo": ctk.CTkFont(DISPLAY_FONT, 17, "bold"),
            "key": ctk.CTkFont(NUM_FONT, 13, "bold"),
            "body": ctk.CTkFont(UI_FONT, 13),
            "body_bold": ctk.CTkFont(UI_FONT, 13, "bold"),
            "small": ctk.CTkFont(UI_FONT, 12),
            "small_bold": ctk.CTkFont(UI_FONT, 12, "bold"),
            "num": ctk.CTkFont(NUM_FONT, 12, "bold"),
            "button": ctk.CTkFont(UI_FONT, 13, "bold"),
        }

        root.title("KoeShot — 声でAIに修正指示")
        root.geometry("600x740")
        root.minsize(560, 520)
        self._build()
        self.overlay = Overlay(root, self.scale)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._place_in_work_area()
        root.after(300, lambda: style_titlebar(root))
        self._last_width = 0
        self._refit_job: str | None = None
        root.bind("<Configure>", self._on_root_configure, add="+")

        try:
            self.ctrl.start()
        except Exception as e:
            messagebox.showerror("KoeShot", f"ホットキーを登録できませんでした。\n{e}")
        self.set_hotkey_label()
        self._render_session()
        root.after(40, self._poll)

    def set_hotkey_label(self) -> None:
        self.keycap.configure(text=f" {self.ctrl.hotkey.label} ")

    def request_restart(self) -> None:
        """KoeShot を開き直す（実際の起動し直しは app.main がウィンドウを閉じたあとに行う）。"""
        self.restart_requested = True
        self._on_close()

    def _place_in_work_area(self) -> None:
        """タスクバーに重ならないよう、作業領域に収まる高さにして中央に置く。"""
        try:
            self.root.update_idletasks()
            l, t, r, b = work_area_for_window(user32.GetAncestor(self.root.winfo_id(), 2))
            w = int(600 * self.scale)
            h = min(int(740 * self.scale), int((b - t) * 0.94))
            x, y = l + ((r - l) - w) // 2, t + max(0, ((b - t) - h) // 2 - 10)
            tk.Wm.wm_geometry(self.root, f"{w}x{h}+{x}+{y}")
        except Exception as e:
            print(f"[ui] 位置を調整できませんでした: {e!r}")

    # ---- 部品 ----
    def text_button(self, master, text: str, icon: str | None, command, color: str | None = None,
                    height: int = 30) -> ctk.CTkButton:
        color = color or T["TEXT"]
        return ctk.CTkButton(
            master, text=text, image=glyph(icon, 14, color) if icon else None, compound="left", width=0, height=height,
            corner_radius=6, font=self.F["small"], fg_color="transparent", hover_color=T["HOVER"], text_color=color,
            command=command,
        )

    def icon_button(self, master, icon: str, command, color: str | None = None) -> ctk.CTkButton:
        return ctk.CTkButton(master, text="", image=glyph(icon, 14, color or T["SUBTLE"]), width=28, height=28, corner_radius=6,
                             fg_color="transparent", hover_color=T["HOVER"], command=command)

    # ---- レイアウト ----
    def _build(self) -> None:
        F = self.F
        # ヘッダー
        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(12, 10))
        self._logo = None
        try:
            logo = Image.open(ICON_PNG)
            self._logo = ctk.CTkImage(light_image=logo, dark_image=logo, size=(22, 22))
            ctk.CTkLabel(head, text="", image=self._logo, width=22).pack(side="left")
        except Exception:
            pass
        ctk.CTkLabel(head, text="KoeShot", font=F["logo"], text_color=T["TEXT"]).pack(side="left", padx=(8, 0))
        self.status_text = ctk.CTkLabel(head, text="", font=F["small"], text_color=T["MUTED"])
        self.status_text.pack(side="right")
        self.status_dot = ctk.CTkLabel(head, text="●", font=F["small"], width=0)
        self.status_dot.pack(side="right", padx=(0, 6))
        self._set_status("loading")

        # 操作の帯（ホットキーと撮影範囲）
        hline(self.root).pack(fill="x")
        band = ctk.CTkFrame(self.root, fg_color=T["SURFACE"], corner_radius=0)
        band.pack(fill="x")
        line = ctk.CTkFrame(band, fg_color="transparent")
        line.pack(fill="x", padx=18, pady=(12, 8))
        self.keycap = ctk.CTkLabel(line, text=" F9 ", height=26, corner_radius=5, font=F["key"], text_color=T["TEXT"],
                                   fg_color=T["SEG_ON"])
        self.keycap.pack(side="left")
        ctk.CTkLabel(line, text="を押しながら話す", font=F["body_bold"], text_color=T["TEXT"]).pack(side="left", padx=(10, 0))
        ctk.CTkLabel(line, text="離すと1件追加", font=F["small"], text_color=T["MUTED"]).pack(side="left", padx=(12, 0))
        mode = ctk.CTkFrame(band, fg_color="transparent")
        mode.pack(fill="x", padx=18, pady=(0, 12))
        ctk.CTkLabel(mode, text="撮影範囲", font=F["small"], text_color=T["MUTED"]).pack(side="left", padx=(0, 10))
        self.mode_labels = {"window": "アクティブウィンドウ", "screen": "画面全体"}
        self.mode_seg = ctk.CTkSegmentedButton(
            mode, values=list(self.mode_labels.values()), height=28, corner_radius=6, font=F["small"],
            fg_color=T["SEG"], selected_color=T["SEG_ON"], selected_hover_color=T["SEG_ON"],
            unselected_color=T["SEG"], unselected_hover_color=T["HOVER"], text_color=T["TEXT"],
            command=lambda v: self._set_mode(next(k for k, lab in self.mode_labels.items() if lab == v)),
        )
        self.mode_seg.pack(side="left")
        self.monitor_choices: list[tuple[str, object]] = []
        self.monitor_var = tk.StringVar()
        self.monitor_box = ctk.CTkOptionMenu(
            mode, variable=self.monitor_var, values=["カーソルのある画面"], height=28, corner_radius=6, width=200,
            font=F["small"], dropdown_font=F["small"], fg_color=T["SEG"], button_color=T["SEG"],
            button_hover_color=T["HOVER"], text_color=T["TEXT"], dropdown_fg_color=T["PANEL"],
            dropdown_hover_color=T["HOVER"], dropdown_text_color=T["TEXT"], dynamic_resizing=False,
            command=lambda v: self._on_monitor_selected(),
        )
        self._refresh_monitors()
        self._set_mode(self.cfg.get("capture_mode") or "window", save=False)
        hline(self.root).pack(fill="x")

        # 一覧の見出し
        lh = ctk.CTkFrame(self.root, fg_color="transparent")
        lh.pack(fill="x", padx=18, pady=(10, 4))
        self.count_label = ctk.CTkLabel(lh, text="指摘", font=F["small_bold"], text_color=T["MUTED"])
        self.count_label.pack(side="left")
        self.text_button(lh, "新しいセッション", "add", self._new_session, color=T["MUTED"], height=24).pack(side="right")
        self.session_label = ctk.CTkLabel(lh, text="", font=F["small"], text_color=T["SUBTLE"])
        self.session_label.pack(side="right", padx=(0, 6))

        # 下のボタン（一覧より先に pack して、一覧が残りの高さを使うようにする）
        foot = ctk.CTkFrame(self.root, fg_color="transparent")
        foot.pack(side="bottom", fill="x")
        self.toast = ctk.CTkLabel(foot, text="", height=30, corner_radius=6, font=F["small"], anchor="w", fg_color=T["SURFACE"])
        self._foot_line = hline(foot)
        self._foot_line.pack(fill="x")
        row = ctk.CTkFrame(foot, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=10)
        self.text_button(row, "テキストをコピー", "copy", self._copy_plain).pack(side="left")
        self.text_button(row, "書き出す", "package", self._export_package).pack(side="left", padx=(2, 0))
        self.text_button(row, "フォルダ", "folder", self._open_folder).pack(side="left", padx=(2, 0))
        self.send_btn = ctk.CTkButton(
            row, text="まとめてAIに渡す", image=glyph("send", 14, T["ACCENT_TEXT"]), compound="left", height=34,
            corner_radius=6, font=F["button"], fg_color=T["ACCENT"], hover_color=T["ACCENT_H"], text_color=T["ACCENT_TEXT"],
            text_color_disabled=T["SUBTLE"], command=self._send,
        )
        self.send_btn.pack(side="right")
        self.icon_button(row, "settings", self._open_config, color=T["MUTED"]).pack(side="right", padx=(0, 6))

        # 一覧（スクロール）
        self.list_frame = ctk.CTkScrollableFrame(
            self.root, fg_color="transparent", corner_radius=0, scrollbar_button_color=T["BORDER"],
            scrollbar_button_hover_color=T["SUBTLE"],
        )
        self.list_frame.pack(fill="both", expand=True, padx=(10, 4), pady=(0, 6))
        self.empty = ctk.CTkFrame(self.list_frame, fg_color="transparent")
        try:
            big = Image.open(ICON_PNG)
            self._empty_icon = ctk.CTkImage(light_image=big, dark_image=big, size=(44, 44))
            ctk.CTkLabel(self.empty, text="", image=self._empty_icon).pack(pady=(48, 12))
        except Exception:
            pass
        ctk.CTkLabel(self.empty, text="まだ指摘はありません", font=F["body_bold"], text_color=T["TEXT"]).pack()
        ctk.CTkLabel(self.empty, text="直したい画面を出して、ホットキーを押しながら話してください。\n撮ったものは最後にまとめてAIに渡せます。",
                     font=F["small"], text_color=T["MUTED"], justify="center").pack(pady=(6, 0))

    # ---- 状態表示 ----
    def _set_status(self, kind: str) -> None:
        color, text = {"ready": ("SUCCESS", "準備完了"), "loading": ("WARN", "読み込み中…"), "error": ("DANGER", "エラー")}[kind]
        self.status_dot.configure(text_color=T[color])
        self.status_text.configure(text=text)

    def _flash(self, text: str, seconds: float = 4.0, kind: str | None = None) -> None:
        kind = kind or ("error" if text.startswith("⚠") else "success")
        color = {"success": T["SUCCESS"], "error": T["DANGER"], "info": T["ACCENT_SOFT"]}[kind]
        self.toast.configure(text=f"  {text}", text_color=color)
        if not self.toast.winfo_ismapped():
            self.toast.pack(fill="x", padx=12, pady=(8, 0), before=self._foot_line)
        self._toast_kind = kind
        self._flash_until = time.time() + seconds if seconds else 0.0

    def _hide_toast(self) -> None:
        self._flash_until = 0.0
        self._toast_kind = ""
        self.toast.pack_forget()

    # ---- 撮影範囲 ----
    def _set_mode(self, mode: str, save: bool = True) -> None:
        mode = mode if mode in self.mode_labels else "window"
        self.mode_seg.set(self.mode_labels[mode])
        if mode == "screen":
            self._refresh_monitors()
            self.monitor_box.pack(side="left", padx=(8, 0))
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
        self.monitor_var.set(next((c[0] for c in choices if str(c[1]) == str(current)), choices[0][0]))

    def _on_monitor_selected(self) -> None:
        label = self.monitor_var.get()
        self.cfg["capture_monitor"] = next((c[1] for c in self.monitor_choices if c[0] == label), "cursor")
        config.save(self.cfg)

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
            if not self.empty.winfo_ismapped():
                self.empty.pack(fill="x")
        else:
            self.empty.pack_forget()
        for i, eid in enumerate(sorted(self.cards), 1):
            self.cards[eid]["num"].configure(text=f"#{i}")
        self.count_label.configure(text=f"指摘  {n}件" if n else "指摘")
        if s:
            self.session_label.configure(text=s.path.name + ("　AIに渡し済み・次の撮影から新しいセッション" if s.sent_at else ""))
        else:
            self.session_label.configure(text="新しいセッション")
        if s and self._send_pending is s:
            self.send_btn.configure(state="normal", text=f"完了後にコピー（残り{s.busy_count()}件）")
        else:
            self.send_btn.configure(state="normal" if n else "disabled", fg_color=T["ACCENT"] if n else T["SEG"],
                                    text="まとめてAIに渡す")

    def _thumb(self, s: Session, e: Entry) -> ctk.CTkImage | None:
        try:
            with Image.open(s.path / e.image) as im:
                im = im.convert("RGB")
                tw, th = self.THUMB
                k = min(tw / im.width, th / im.height)
                lw, lh = max(1, round(im.width * k)), max(1, round(im.height * k))
                # 高 DPI でもぼやけないよう、表示サイズの2倍で作る
                px = rounded(im.resize((lw * 2, lh * 2), Image.LANCZOS), 8)
                return ctk.CTkImage(light_image=px, dark_image=px, size=(lw, lh))
        except Exception:
            return None

    def _add_card(self, s: Session, e: Entry) -> None:
        F = self.F
        f = ctk.CTkFrame(self.list_frame, fg_color=T["PANEL"], corner_radius=8, border_width=1, border_color=T["BORDER"])
        f.pack(fill="x", padx=(6, 6), pady=4)
        f.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(f, fg_color="transparent")
        left.grid(row=0, column=0, rowspan=2, padx=(10, 10), pady=10, sticky="n")
        thumb = self._thumb(s, e)
        img = ctk.CTkButton(left, text="" if thumb else "(画像なし)", image=thumb, width=self.THUMB[0], height=self.THUMB[1],
                            fg_color=T["INPUT"], hover_color=T["HOVER"], corner_radius=4, border_spacing=0,
                            command=lambda eid=e.id: self._open_editor(eid))
        img.image = thumb
        img.pack()
        pen = ctk.CTkButton(left, text="", image=glyph("edit", 12, T["ACCENT_SOFT"]), compound="left", height=24, width=self.THUMB[0],
                            corner_radius=5, font=F["small"], fg_color="transparent", hover_color=T["HOVER"],
                            text_color=T["ACCENT_SOFT"], command=lambda eid=e.id: self._open_editor(eid))
        pen.pack(pady=(4, 0))

        head = ctk.CTkFrame(f, fg_color="transparent")
        head.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(8, 4))
        num = ctk.CTkLabel(head, text="", font=F["num"], text_color=T["MUTED"], width=0)
        num.pack(side="left")
        # 右側（削除・再認識・状態）を先に pack して、幅が足りないときは説明文の方を削る
        self.icon_button(head, "delete", lambda eid=e.id: self._delete(eid)).pack(side="right")
        retry = self.icon_button(head, "refresh", lambda eid=e.id: self.ctrl.retranscribe(s, eid))
        state = ctk.CTkLabel(head, text="", font=F["small"], width=0)
        state.pack(side="right", padx=(0, 6))
        app = e.process.removesuffix(".exe") if e.process else ""
        label = app + (f" — {e.title}" if e.title and e.title.lower() != app.lower() else "")
        meta = ctk.CTkLabel(head, text="", font=F["small"], text_color=T["MUTED"], anchor="w")
        meta.pack(side="left", fill="x", expand=True, padx=(8, 0))
        meta.full = (e.time[11:16], label)

        txt = ctk.CTkTextbox(f, height=70, corner_radius=6, border_width=1, border_color=T["INPUT"], fg_color=T["INPUT"],
                             text_color=T["TEXT"], font=F["body"], wrap="char", border_spacing=5, activate_scrollbars=False)
        txt.grid(row=1, column=1, sticky="nsew", padx=(0, 10), pady=(0, 10))
        txt.bind("<KeyRelease>", lambda ev, eid=e.id: (self._schedule_text_save(eid), self._fit_text(txt)))
        txt.bind("<<Paste>>", lambda ev, eid=e.id: self.root.after(10, lambda: (self._schedule_text_save(eid), self._fit_text(txt))))
        txt.bind("<FocusIn>", lambda ev: txt.configure(border_color=T["ACCENT"]))
        txt.bind("<FocusOut>", lambda ev: txt.configure(border_color=T["INPUT"]))
        self.cards[e.id] = {"frame": f, "num": num, "state": state, "text": txt, "retry": retry,
                            "img": img, "pen": pen, "meta": meta}
        self._update_card(s, e)

    def _update_card(self, s: Session, e: Entry) -> None:
        c = self.cards.get(e.id)
        if not c:
            return
        txt: ctk.CTkTextbox = c["text"]
        if e.status in ENTRY_STATES:
            label, color = ENTRY_STATES[e.status]
            c["state"].configure(text=label, text_color=T[color])
        else:
            c["state"].configure(text="")
        # 状態の文字が出ているときは、そのぶんアプリ名・タイトルを短く切る
        t, label = c["meta"].full
        c["meta"].configure(text=f"{t}   {_clip(label, 22 if e.status in ENTRY_STATES else 32)}")
        c["pen"].configure(text=f" 書き込み {len(e.strokes)}本" if e.strokes else " 線を書き込む")
        # 再認識は、文字起こしに失敗して音声がまだメモリに残っている項目だけ
        if e.status == "error" and self.ctrl.has_audio(s, e.id):
            c["retry"].pack(side="right", before=c["state"])
        else:
            c["retry"].pack_forget()
        busy = e.status in ("transcribing", "recording")
        txt.configure(state="normal")
        if busy:
            txt.delete("1.0", "end")
            txt.insert("1.0", "文字起こし中…")
            txt.configure(state="disabled", text_color=T["SUBTLE"])
        else:
            current = txt.get("1.0", "end-1c")
            if current != e.text and self.root.focus_get() not in (txt, getattr(txt, "_textbox", None)):
                txt.delete("1.0", "end")
                txt.insert("1.0", e.text)
            txt.configure(text_color=T["TEXT"])
        self.root.after(120, lambda: self._fit_text(txt))

    def _fit_text(self, txt: ctk.CTkTextbox) -> None:
        """指示の長さに合わせて入力欄の高さを 3〜7 行で変える（行数が変わったときだけ）。"""
        try:
            if not txt.winfo_exists():
                return
            n = txt._textbox.count("1.0", "end", "update", "displaylines")
            n = n[0] if isinstance(n, tuple) else n
            n = max(3, min(7, int(n or 1)))
            if getattr(txt, "_fit_lines", None) == n:
                return
            txt._fit_lines = n
            line = self.F["body"].metrics("linespace") / self.scale
            txt.configure(height=int(n * line + 16))
        except Exception:
            pass

    def _on_root_configure(self, e) -> None:
        # ウィンドウの幅が変わると折り返しが変わるので、少し待ってから全カードの高さを合わせ直す
        if e.widget is not self.root or e.width == self._last_width:
            return
        self._last_width = e.width
        if self._refit_job:
            self.root.after_cancel(self._refit_job)
        self._refit_job = self.root.after(250, self._refit_all)

    def _refit_all(self) -> None:
        self._refit_job = None
        for c in self.cards.values():
            self._fit_text(c["text"])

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
            ed.saved_label.configure(text="保存しました ✓", text_color=T["SUCCESS"])
        c, e = self.cards.get(eid), s.get(eid)
        if not c or not e or s is not self.ctrl.session:
            return
        thumb = self._thumb(s, e)
        c["img"].configure(image=thumb)
        c["img"].image = thumb
        self._update_card(s, e)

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
            self._hide_toast()
        self.root.after(40, self._poll)

    def _handle(self, kind: str, *args) -> None:
        if kind == "status":
            text = self.model_status = args[0]
            if text.startswith("準備完了"):
                self._set_status("ready")
                if self._toast_kind == "info":
                    self._hide_toast()
            elif text.startswith("⚠"):
                self._set_status("error")
                self._flash(text, 0)
            else:
                self._set_status("loading")
                if not self._toast_kind:
                    self._flash("音声認識モデルを読み込んでいます（初回はダウンロードに数分かかります）", 0, "info")
        elif kind == "flash":
            self._flash(args[0])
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
                self.root.after(80, lambda: self.list_frame._parent_canvas.yview_moveto(1.0))
            self._refresh_meta()
            # 「まとめてAIに渡す」が文字起こし待ちなら、終わった時点で自動で渡す
            if self._send_pending is s and s.busy_count() == 0:
                self._do_send(s, auto=True)

    # ---- ボタン ----
    def _delete(self, eid: int) -> None:
        s = self.ctrl.session
        if not s:
            return
        ed = self.editors.pop(eid, None)
        if ed and ed.top.winfo_exists():
            ed.top.destroy()
        self.ctrl.forget_audio(s, eid)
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
            self._flash("文字起こしが終わったら自動でコピーします（もう一度押すと今すぐ）", 6, "info")
            return
        self._do_send(s)

    def _do_send(self, s: Session, auto: bool = False) -> None:
        self._send_pending = None
        self._flush_text_saves()
        md = s.write_feedback()
        self._copy(s.prompt_text())
        s.mark_sent()
        self._refresh_meta()
        self._flash(f"{'文字起こしが終わったので' if auto else ''}コピーしました。Claude Code などに貼り付けてください（{md.name}）", 10)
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
        self._flash("指示テキストをコピーしました（画像は「フォルダ」からドラッグ）", 6)

    def _export_dir(self) -> Path:
        """書き出しの保存先の初期フォルダ。前回の場所 → ダウンロード → デスクトップ → ホームの順。"""
        last = self.cfg.get("export_dir")
        candidates = [Path(last)] if last else []
        candidates += [Path.home() / "Downloads", Path.home() / "Desktop", Path.home()]
        return next((p for p in candidates if p.is_dir()), Path.home())

    def _export_package(self) -> None:
        """指示と画像を1つの zip にまとめて保存する（他の人に渡す用）。"""
        s = self.ctrl.session
        if not s or not s.entries:
            self._flash("書き出す指摘がまだありません", 4, "info")
            return
        self._flush_text_saves()
        busy = s.busy_count()
        if busy and not messagebox.askyesno("KoeShot", f"文字起こし中の項目が{busy}件あります。\nこのまま書き出しますか？（その項目は指示なしになります）"):
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="パッケージを書き出す", initialdir=str(self._export_dir()),
            initialfile=f"KoeShot_{s.path.name}.zip", defaultextension=".zip", filetypes=[("zip ファイル", "*.zip")],
        )
        if not path:
            return
        try:
            out = s.export_package(Path(path))
        except Exception as e:
            print(f"[export] {e!r}")
            self._flash(f"⚠ 書き出せませんでした: {e}", 10)
            return
        self.cfg["export_dir"] = str(out.parent)
        config.save(self.cfg)
        self._flash(f"指示と画像を書き出しました（{out.name}）。このファイルを渡してください", 10)
        try:  # 書き出したファイルを選んだ状態でエクスプローラーを開く
            subprocess.Popen(f'explorer /select,"{out}"')
        except Exception:
            pass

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
        from .ui_settings import SettingsWindow

        if self.settings_win and self.settings_win.top.winfo_exists():
            self.settings_win.top.lift()
            self.settings_win.top.focus_force()
            return
        self.settings_win = SettingsWindow(self)

    def _on_close(self) -> None:
        self._flush_text_saves()
        s = self.ctrl.session
        if s and s.busy_count():
            what = "再起動" if self.restart_requested else "終了"
            if not messagebox.askyesno("KoeShot", f"文字起こし中の項目があります。{what}しますか？\n（録音は保存していないので、その項目は文字起こしされません）"):
                self.restart_requested = False
                return
        if self.settings_win:
            self.settings_win.close()
        self.ctrl.stop()
        self.root.destroy()
