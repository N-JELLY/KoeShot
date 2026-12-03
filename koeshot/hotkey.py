"""押している間だけ反応するグローバルホットキー（Windows 低レベルフック）。

RegisterHotKey は「離した」を拾えないので、WH_KEYBOARD_LL / WH_MOUSE_LL で
押下と解放の両方を受け取る。ホットキーのキー自体は前面のアプリに届かないよう握りつぶす。
フックのコールバックは素早く返さないと Windows にフックを外されるので、
on_press / on_release ではキューに積むだけにすること。
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x207, 0x208
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x20B, 0x20C
WM_QUIT = 0x12


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

_NAMED_VK = {
    "pause": 0x13, "break": 0x13, "scrolllock": 0x91, "capslock": 0x14,
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "apps": 0x5D, "menu": 0x5D, "printscreen": 0x2C,
    "rctrl": 0xA3, "rightctrl": 0xA3, "ralt": 0xA5, "rightalt": 0xA5, "rshift": 0xA1,
    "lctrl": 0xA2, "lalt": 0xA4, "lshift": 0xA0,
    "muhenkan": 0x1D, "nonconvert": 0x1D, "henkan": 0x1C, "convert": 0x1C, "kana": 0x15,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63, "numpad4": 0x64,
    "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67, "numpad8": 0x68, "numpad9": 0x69,
}
_MOUSE_BUTTONS = {"xbutton1": 1, "mouse4": 1, "back": 1, "xbutton2": 2, "mouse5": 2, "forward": 2, "mbutton": 3, "middle": 3}
_MODIFIERS = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": (0x5B, 0x5C)}


def parse(spec: str) -> dict:
    """"ctrl+shift+f9" のような文字列を解釈する。"""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("hotkey が空です")
    *mods, main = parts
    for m in mods:
        if m not in _MODIFIERS:
            raise ValueError(f"不明な修飾キー: {m}")
    result = {"mods": mods, "vk": None, "mouse": None, "label": "+".join(p.upper() if len(p) <= 3 else p.capitalize() for p in parts)}
    if main in _MOUSE_BUTTONS:
        result["mouse"] = _MOUSE_BUTTONS[main]
        names = {1: "マウス戻るボタン", 2: "マウス進むボタン", 3: "マウス中ボタン"}
        result["label"] = "+".join([m.capitalize() for m in mods] + [names[result["mouse"]]])
    elif main in _NAMED_VK:
        result["vk"] = _NAMED_VK[main]
    elif len(main) >= 2 and main[0] == "f" and main[1:].isdigit() and 1 <= int(main[1:]) <= 24:
        result["vk"] = 0x70 + int(main[1:]) - 1
    elif len(main) == 1 and main.isalnum():
        result["vk"] = ord(main.upper())
    else:
        raise ValueError(f"不明なキー: {main}")
    return result


def _down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class PushToTalkHotkey:
    def __init__(self, spec: str, on_press, on_release):
        self.key = parse(spec)
        self.on_press = on_press
        self.on_release = on_release
        self.active = False
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._error: str | None = None

    @property
    def label(self) -> str:
        return self.key["label"]

    def _mods_ok(self) -> bool:
        for m in self.key["mods"]:
            vk = _MODIFIERS[m]
            if isinstance(vk, tuple):
                if not any(_down(v) for v in vk):
                    return False
            elif not _down(vk):
                return False
        return True

    def _fire(self, pressed: bool) -> None:
        try:
            (self.on_press if pressed else self.on_release)()
        except Exception as e:  # フック内で例外を出すとフックごと死ぬので握る
            print(f"[hotkey] callback error: {e}")

    def _kb_proc(self, n_code, w_param, l_param):
        try:
            if n_code == HC_ACTION:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if kb.vkCode == self.key["vk"]:
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        if self.active:
                            return 1  # キーリピートは無視して握りつぶす
                        if self._mods_ok():
                            self.active = True
                            self._fire(True)
                            return 1
                    elif w_param in (WM_KEYUP, WM_SYSKEYUP) and self.active:
                        self.active = False
                        self._fire(False)
                        return 1
        except Exception as e:
            print(f"[hotkey] kb hook error: {e}")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _mouse_proc(self, n_code, w_param, l_param):
        try:
            if n_code == HC_ACTION and w_param in (WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP):
                ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if w_param in (WM_MBUTTONDOWN, WM_MBUTTONUP):
                    button = 3
                else:
                    button = (ms.mouseData >> 16) & 0xFFFF
                if button == self.key["mouse"]:
                    if w_param in (WM_XBUTTONDOWN, WM_MBUTTONDOWN):
                        if not self.active and self._mods_ok():
                            self.active = True
                            self._fire(True)
                            return 1
                    elif self.active:
                        self.active = False
                        self._fire(False)
                        return 1
        except Exception as e:
            print(f"[hotkey] mouse hook error: {e}")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        hmod = kernel32.GetModuleHandleW(None)
        if self.key["mouse"]:
            self._proc = HOOKPROC(self._mouse_proc)
            hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, hmod, 0)
        else:
            self._proc = HOOKPROC(self._kb_proc)
            hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, hmod, 0)
        if not hook:
            self._error = f"フックを設定できませんでした (error {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hook)

    def start(self) -> None:
        # 一度止めたあとに start し直せるよう、状態を戻してから始める
        self._ready.clear()
        self._error = None
        self._thread_id = 0
        self.active = False
        self._thread = threading.Thread(target=self._run, name="hotkey-hook", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        if self._error:
            raise RuntimeError(self._error)

    def stop(self) -> None:
        if self._thread and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(2)
        self._thread_id = 0
        self.active = False
