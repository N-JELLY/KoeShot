"""設定画面。変えた項目はその場で保存して反映する（配色・モデル・スレッド数だけは再起動で反映）。"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog
from typing import TYPE_CHECKING

import customtkinter as ctk

from . import config
from .audio import MicMonitor, list_input_devices
from .hotkey import parse as parse_hotkey
from .theme import THEMES, T
from .ui import ICON_ICO, _clip, hline, style_titlebar

if TYPE_CHECKING:
    from .ui import App

DEFAULT_MIC = "Windows の既定のマイク"
MODELS = {"高精度": "large-v3-turbo", "軽量": "small"}
THEME_ORDER = ("graphite", "sumi", "teal", "amber")
RESTART_KEYS = ("model", "cpu_threads", "theme")

# Tk のキー名 → ホットキー設定での名前
_KEYSYM = {
    "space": "space", "Pause": "pause", "Scroll_Lock": "scrolllock", "Insert": "insert", "Delete": "delete",
    "Home": "home", "End": "end", "Prior": "pageup", "Next": "pagedown", "Up": "up", "Down": "down",
    "Left": "left", "Right": "right", "Caps_Lock": "capslock", "Muhenkan": "muhenkan", "Henkan": "henkan",
    "Henkan_Mode": "henkan", "App": "apps", "Menu": "apps", "Return": "enter", "Tab": "tab", "BackSpace": "backspace",
}
_MODIFIER_KEYSYMS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Win_L", "Win_R",
                     "Super_L", "Super_R", "Meta_L", "Meta_R"}
# 単体で割り当てると普段の入力ができなくなるキー（Ctrl などと組み合わせれば使える）
_NEEDS_MODIFIER = {"space", "enter", "tab", "backspace"}


def keysym_to_spec(keysym: str, state: int) -> str | None:
    """押されたキーをホットキー設定の文字列にする。修飾キー単体なら None、使えないキーなら空文字。"""
    if keysym in _MODIFIER_KEYSYMS:
        return None
    if keysym.startswith("F") and keysym[1:].isdigit():
        main = keysym.lower()
    elif keysym.startswith("KP_") and keysym[3:].isdigit():
        main = "numpad" + keysym[3:]
    elif len(keysym) == 1 and keysym.isalnum():
        main = keysym.lower()
    else:
        main = _KEYSYM.get(keysym)
    if not main:
        return ""
    mods = []
    if state & 0x0004:
        mods.append("ctrl")
    if state & 0x20000:  # Windows の Tk は Alt をこのビットで返す
        mods.append("alt")
    if state & 0x0001:
        mods.append("shift")
    return "+".join(mods + [main])


def check_spec(spec: str) -> str | None:
    """使えないホットキーなら理由を返す。"""
    *mods, main = spec.split("+")
    if not mods and (len(main) == 1 or main in _NEEDS_MODIFIER):
        return "文字キーや Space・Enter などは、Ctrl・Alt・Shift と組み合わせてください"
    try:
        parse_hotkey(spec)
    except ValueError as e:
        return str(e)
    return None


class SettingsWindow:
    def __init__(self, app: "App"):
        self.app = app
        self.cfg = app.cfg
        self.F = F = app.F
        self.monitor = MicMonitor()
        self.capturing = False
        self.restart_shown = False
        self._vocab_job: str | None = None

        top = self.top = ctk.CTkToplevel(app.root, fg_color=T["BG"])
        try:
            top.iconbitmap(str(ICON_ICO))
        except Exception:
            pass
        top.title("KoeShot の設定")
        top.geometry("560x700")
        top.minsize(520, 460)

        # 下のバー（先に pack して、本体が残りの高さを使うようにする）
        foot = ctk.CTkFrame(top, fg_color=T["SURFACE"], corner_radius=0)
        foot.pack(side="bottom", fill="x")
        hline(top).pack(side="bottom", fill="x")
        row = ctk.CTkFrame(foot, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=10)
        app.text_button(row, "config.json を開く", None, self._open_json, color=T["MUTED"]).pack(side="left")
        ctk.CTkButton(row, text="閉じる", width=80, height=32, corner_radius=6, font=F["button"], fg_color="transparent",
                      border_width=1, border_color=T["BORDER"], hover_color=T["HOVER"], text_color=T["TEXT"],
                      command=self.close).pack(side="right")
        self.restart_btn = ctk.CTkButton(row, text="今すぐ再起動", width=0, height=32, corner_radius=6, font=F["button"],
                                         fg_color=T["ACCENT"], hover_color=T["ACCENT_H"], text_color=T["ACCENT_TEXT"],
                                         command=self._restart)
        self.restart_note = ctk.CTkLabel(row, text="再起動すると反映されます", font=F["small"], text_color=T["MUTED"])

        self.body = ctk.CTkScrollableFrame(top, fg_color="transparent", scrollbar_button_color=T["BORDER"],
                                           scrollbar_button_hover_color=T["SUBTLE"])
        self.body.pack(fill="both", expand=True, padx=(10, 4), pady=(6, 0))
        self._build_recording()
        self._build_hotkey()
        self._build_transcription()
        self._build_look()
        self._build_folder()
        self._update_restart()

        self._open_monitor()
        self._tick()
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda e: self._cancel_capture() if self.capturing else self.close())
        top.update_idletasks()
        x, y = app.root.winfo_rootx() + 40, app.root.winfo_rooty() + 30
        tk.Wm.wm_geometry(top, f"+{x}+{y}")
        top.after(80, lambda: (top.lift(), top.focus_force(), style_titlebar(top)))

    # ---- 部品 ----
    def _section(self, title: str) -> ctk.CTkFrame:
        ctk.CTkLabel(self.body, text=title, font=self.F["small_bold"], text_color=T["MUTED"], anchor="w").pack(
            fill="x", padx=6, pady=(14, 6))
        panel = ctk.CTkFrame(self.body, fg_color=T["PANEL"], corner_radius=8, border_width=1, border_color=T["BORDER"])
        panel.pack(fill="x", padx=4)
        return panel

    def _row(self, panel, title: str, desc: str | None = None, restart: bool = False) -> ctk.CTkFrame:
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=10)
        # 中身がないときに既定の大きさ（200px）を取らないよう、最小の大きさを 1px にしておく
        right = ctk.CTkFrame(row, fg_color="transparent", width=1, height=1)
        right.pack(side="right")
        left = ctk.CTkFrame(row, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        head = ctk.CTkFrame(left, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text=title, font=self.F["body"], text_color=T["TEXT"], anchor="w").pack(side="left")
        if restart:
            ctk.CTkLabel(head, text="再起動で反映", font=self.F["small"], text_color=T["SUBTLE"]).pack(side="left", padx=(8, 0))
        if desc:
            ctk.CTkLabel(left, text=desc, font=self.F["small"], text_color=T["MUTED"], anchor="w", justify="left",
                         wraplength=210).pack(fill="x")
        return right

    def _sep(self, panel) -> None:
        hline(panel).pack(fill="x", padx=14)

    def _seg(self, master, values, command) -> ctk.CTkSegmentedButton:
        return ctk.CTkSegmentedButton(
            master, values=values, height=30, corner_radius=6, font=self.F["small"], fg_color=T["SEG"],
            selected_color=T["SEG_ON"], selected_hover_color=T["SEG_ON"], unselected_color=T["SEG"],
            unselected_hover_color=T["HOVER"], text_color=T["TEXT"], command=command,
        )

    def _ghost(self, master, text: str, command, width: int = 72) -> ctk.CTkButton:
        return ctk.CTkButton(master, text=text, width=width, height=30, corner_radius=6, font=self.F["small"],
                             fg_color="transparent", border_width=1, border_color=T["BORDER"], hover_color=T["HOVER"],
                             text_color=T["TEXT"], command=command)

    # ---- 録音 ----
    def _build_recording(self) -> None:
        sec = self._section("録音")
        r = self._row(sec, "マイク", "録音に使うマイク")
        self.mic_names = [DEFAULT_MIC] + list_input_devices()
        current = self.cfg.get("input_device")
        if current and current not in self.mic_names:
            self.mic_names.append(current)  # 名前の一部で指定していた設定もそのまま選べるように
        self.mic_var = tk.StringVar(value=current or DEFAULT_MIC)
        self.mic_menu = ctk.CTkOptionMenu(
            r, variable=self.mic_var, values=self.mic_names, width=270, height=30, corner_radius=6, dynamic_resizing=False,
            font=self.F["small"], dropdown_font=self.F["small"], fg_color=T["SEG"], button_color=T["SEG"],
            button_hover_color=T["HOVER"], text_color=T["TEXT"], dropdown_fg_color=T["PANEL"],
            dropdown_hover_color=T["HOVER"], dropdown_text_color=T["TEXT"], command=self._on_mic,
        )
        self.mic_menu.pack()
        self._sep(sec)
        r = self._row(sec, "入力レベル", "声を出してバーが動けば大丈夫です")
        self.meter = ctk.CTkProgressBar(r, width=270, height=8, corner_radius=4, fg_color=T["SEG"], progress_color=T["SUCCESS"])
        self.meter.set(0)
        self.meter.pack(pady=(0, 2))
        self.meter_note = ctk.CTkLabel(r, text="", font=self.F["small"], text_color=T["DANGER"], height=16)
        self.meter_note.pack(anchor="e")
        self._sep(sec)
        r = self._row(sec, "合図音", "録音の始まりと終わりに短い音を鳴らします")
        self.beep_var = tk.BooleanVar(value=bool(self.cfg.get("beep", True)))
        ctk.CTkSwitch(r, text="", variable=self.beep_var, onvalue=True, offvalue=False, width=46, command=self._on_beep,
                      fg_color=T["SEG"], progress_color=T["ACCENT"], button_color="#ffffff",
                      button_hover_color="#f2f2f2").pack()

    def _on_mic(self, label: str) -> None:
        self.app.ctrl.set_microphone(None if label == DEFAULT_MIC else label)
        config.save(self.cfg)
        self._open_monitor()

    def _open_monitor(self) -> None:
        ok = self.monitor.open(self.cfg.get("input_device"))
        self.meter_note.configure(text="" if ok else "このマイクを開けませんでした")

    def _tick(self) -> None:
        if not self.top.winfo_exists():
            return
        self.meter.set(self.monitor.level)
        self.top.after(60, self._tick)

    def _on_beep(self) -> None:
        self.cfg["beep"] = bool(self.beep_var.get())
        self.app.ctrl.beeper.enabled = self.cfg["beep"]
        config.save(self.cfg)

    # ---- ホットキー ----
    def _build_hotkey(self) -> None:
        sec = self._section("ホットキー")
        r = self._row(sec, "押しながら話すキー", "押した瞬間に撮影し、押している間だけ録音します")
        self.change_btn = self._ghost(r, "変更…", self._start_capture)
        self.change_btn.pack(side="right")
        self.key_label = ctk.CTkLabel(r, text=f" {self.app.ctrl.hotkey.label} ", height=28, corner_radius=5,
                                      font=self.F["key"], text_color=T["TEXT"], fg_color=T["SEG_ON"])
        self.key_label.pack(side="right", padx=(0, 8))
        # キー入力待ちのときだけ出す行
        self.capture_box = ctk.CTkFrame(sec, fg_color="transparent")
        ctk.CTkLabel(self.capture_box, text="割り当てたいキーを押してください（Esc で取り消し）。マウスのボタンにするなら：",
                     font=self.F["small"], text_color=T["ACCENT_SOFT"], anchor="w", justify="left", wraplength=480).pack(fill="x")
        btns = ctk.CTkFrame(self.capture_box, fg_color="transparent")
        btns.pack(fill="x", pady=(6, 0))
        self._ghost(btns, "マウスの戻るボタン", lambda: self._apply_hotkey("xbutton1"), width=0).pack(side="left")
        self._ghost(btns, "マウスの進むボタン", lambda: self._apply_hotkey("xbutton2"), width=0).pack(side="left", padx=(6, 0))
        self._ghost(btns, "取り消し", self._cancel_capture).pack(side="right")
        self.key_error = ctk.CTkLabel(self.capture_box, text="", font=self.F["small"], text_color=T["DANGER"], anchor="w", height=18)
        self.key_error.pack(fill="x", pady=(4, 0))

    def _start_capture(self) -> None:
        self.capturing = True
        self.app.ctrl.pause_hotkey()  # 今のキーが握りつぶされず、この画面に届くようにする
        self.key_error.configure(text="")
        self.capture_box.pack(fill="x", padx=14, pady=(0, 12))
        self.change_btn.configure(state="disabled")
        self.key_label.configure(text=" … ")
        self.top.bind("<KeyPress>", self._on_key)
        self.top.focus_force()

    def _on_key(self, e) -> str | None:
        if not self.capturing or e.keysym == "Escape":
            return None
        spec = keysym_to_spec(e.keysym, e.state)
        if spec is None:
            return "break"  # Ctrl などだけ押されたときは、続けて押すキーを待つ
        if spec == "":
            self.key_error.configure(text=f"このキー（{e.keysym}）は使えません")
            return "break"
        self._apply_hotkey(spec)
        return "break"

    def _apply_hotkey(self, spec: str) -> None:
        problem = check_spec(spec)
        if problem:
            self.key_error.configure(text=problem)
            return
        try:
            self.app.ctrl.set_hotkey(spec)
        except Exception as ex:
            self.key_error.configure(text=f"このキーは使えませんでした: {ex}")
            return
        config.save(self.cfg)
        self.app.set_hotkey_label()
        self._end_capture()
        self.app._flash(f"ホットキーを {self.app.ctrl.hotkey.label} にしました", 5)

    def _cancel_capture(self) -> None:
        self._end_capture()
        self.app.ctrl.resume_hotkey()

    def _end_capture(self) -> None:
        self.capturing = False
        self.top.unbind("<KeyPress>")
        self.capture_box.pack_forget()
        self.change_btn.configure(state="normal")
        self.key_label.configure(text=f" {self.app.ctrl.hotkey.label} ")

    # ---- 音声認識 ----
    def _build_transcription(self) -> None:
        sec = self._section("音声認識")
        r = self._row(sec, "モデル", "軽量は数倍速くなりますが、精度は下がります（初回に追加ダウンロード）", restart=True)
        self.model_seg = self._seg(r, list(MODELS), self._on_model)
        self.model_seg.pack()
        current = next((k for k, v in MODELS.items() if v == self.cfg.get("model")), None)
        if current:
            self.model_seg.set(current)
        self._sep(sec)
        r = self._row(sec, "文字起こしのスレッド数", "増やすと速くなりますが、ほかの作業が重くなります", restart=True)
        most = max(2, os.cpu_count() or 4)
        now = int(self.cfg.get("cpu_threads") or 4)
        self.threads_label = ctk.CTkLabel(r, text=str(now), width=28, font=self.F["num"], text_color=T["TEXT"])
        self.threads_label.pack(side="right")
        self.threads = ctk.CTkSlider(r, from_=1, to=most, number_of_steps=most - 1, width=180, fg_color=T["SEG"],
                                     progress_color=T["ACCENT"], button_color=T["ACCENT"], button_hover_color=T["ACCENT_H"],
                                     command=self._on_threads)
        self.threads.set(min(now, most))
        self.threads.pack(side="right", padx=(0, 8))
        self._sep(sec)
        self._row(sec, "固有名詞のヒント", "よく使う名前や用語をカンマ区切りで書くと、正しく文字起こしされやすくなります")
        self.vocab = ctk.CTkTextbox(sec, height=64, corner_radius=6, border_width=1, border_color=T["BORDER"],
                                    fg_color=T["INPUT"], text_color=T["TEXT"], font=self.F["small"], wrap="word")
        self.vocab.pack(fill="x", padx=14, pady=(0, 12))
        self.vocab.insert("1.0", self.cfg.get("vocabulary") or "")
        self.vocab.bind("<KeyRelease>", lambda e: self._schedule_vocab())
        self.vocab.bind("<FocusOut>", lambda e: self._save_vocab())

    def _on_model(self, label: str) -> None:
        self.cfg["model"] = MODELS[label]
        config.save(self.cfg)
        self._update_restart()

    def _on_threads(self, value: float) -> None:
        n = int(round(value))
        self.threads_label.configure(text=str(n))
        if self.cfg.get("cpu_threads") != n:
            self.cfg["cpu_threads"] = n
            config.save(self.cfg)
            self._update_restart()

    def _schedule_vocab(self) -> None:
        if self._vocab_job:
            self.top.after_cancel(self._vocab_job)
        self._vocab_job = self.top.after(600, self._save_vocab)

    def _save_vocab(self) -> None:
        self._vocab_job = None
        text = " ".join(self.vocab.get("1.0", "end").split())
        if text != (self.cfg.get("vocabulary") or ""):
            self.cfg["vocabulary"] = text  # 文字起こしは同じ設定を見ているので、次の項目からすぐ効く
            config.save(self.cfg)

    # ---- 見た目 ----
    def _build_look(self) -> None:
        sec = self._section("見た目")
        r = self._row(sec, "配色", None, restart=True)
        self.theme_seg = self._seg(r, [THEMES[k]["label"] for k in THEME_ORDER], self._on_theme)
        self.theme_seg.pack()
        current = self.cfg.get("theme") if self.cfg.get("theme") in THEMES else "graphite"
        self.theme_seg.set(THEMES[current]["label"])

    def _on_theme(self, label: str) -> None:
        self.cfg["theme"] = next(k for k in THEME_ORDER if THEMES[k]["label"] == label)
        config.save(self.cfg)
        self._update_restart()

    # ---- 保存先 ----
    def _build_folder(self) -> None:
        sec = self._section("保存先")
        r = self._row(sec, "フォルダ", "スクショと文字起こしを保存する場所。新しいセッションから使います")
        self._ghost(r, "開く", lambda: os.startfile(self.app.ctrl.base)).pack(side="right")
        self._ghost(r, "変更…", self._change_folder).pack(side="right", padx=(0, 6))
        self.folder_label = ctk.CTkLabel(sec, text="", font=self.F["small"], text_color=T["SUBTLE"], anchor="w")
        self.folder_label.pack(fill="x", padx=14, pady=(0, 10))
        self._show_folder()
        ctk.CTkFrame(self.body, fg_color="transparent", height=12).pack()

    def _show_folder(self) -> None:
        self.folder_label.configure(text=_clip(str(self.app.ctrl.base), 70))

    def _change_folder(self) -> None:
        path = filedialog.askdirectory(parent=self.top, initialdir=str(self.app.ctrl.base), title="保存先のフォルダ")
        if not path:
            return
        self.cfg["output_dir"] = path
        self.app.ctrl.base = config.output_dir(self.cfg)
        config.save(self.cfg)
        self._show_folder()
        self.app._flash("保存先を変えました（新しいセッションから使います）", 6)

    # ---- 再起動・その他 ----
    def _update_restart(self) -> None:
        """再起動しないと反映されない項目が、起動したときから変わっていれば「今すぐ再起動」を出す。"""
        changed = any(self.cfg.get(k) != self.app.boot.get(k) for k in RESTART_KEYS)
        if changed == self.restart_shown:
            return
        self.restart_shown = changed
        if changed:
            self.restart_btn.pack(side="right", padx=(0, 8))
            self.restart_note.pack(side="right", padx=(0, 8))
        else:
            self.restart_btn.pack_forget()
            self.restart_note.pack_forget()

    def _restart(self) -> None:
        self.close()
        self.app.request_restart()

    def _open_json(self) -> None:
        os.startfile(config.CONFIG_PATH)

    def close(self) -> None:
        if self.capturing:
            self._cancel_capture()
        self._save_vocab()
        self.monitor.close()
        if self.top.winfo_exists():
            self.top.destroy()
        self.app.settings_win = None
