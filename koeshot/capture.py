"""アクティブウィンドウのキャプチャとカーソル位置の描き込み。"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass

import mss
from PIL import Image, ImageDraw

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

DWMWA_EXTENDED_FRAME_BOUNDS = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MONITOR_DEFAULTTONEAREST = 2

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.MonitorFromPoint.restype = wintypes.HMONITOR
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]


def enable_dpi_awareness() -> None:
    """座標を物理ピクセルで扱うため、ウィンドウを作る前に一度だけ呼ぶ。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()


def cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


@dataclass
class Shot:
    image: Image.Image
    title: str  # 前面ウィンドウのタイトル
    process: str  # 前面ウィンドウの実行ファイル名
    scope: str  # 撮影範囲の説明（「アクティブウィンドウ」「画面全体（モニター2）」など）


def _window_title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _process_name(hwnd) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _window_rect(hwnd) -> tuple[int, int, int, int] | None:
    r = wintypes.RECT()
    # DWM の枠（影を含まない見た目どおりの範囲）を優先
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    return r.left, r.top, r.right, r.bottom


def _monitor_rect_at(x: int, y: int) -> tuple[int, int, int, int]:
    mon = user32.MonitorFromPoint(wintypes.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    r = mi.rcMonitor
    return r.left, r.top, r.right, r.bottom


def work_area_for_window(hwnd) -> tuple[int, int, int, int]:
    """そのウィンドウがいるモニターの作業領域（タスクバーを除く）。"""
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    r = mi.rcWork
    return r.left, r.top, r.right, r.bottom


def list_monitors() -> list[dict]:
    """[{index, label, rect}]。index は mss のモニター番号（1始まり）。"""
    with mss.MSS() as sct:
        mons = sct.monitors[1:]
    out = []
    for i, m in enumerate(mons, 1):
        primary = m["left"] == 0 and m["top"] == 0
        out.append({
            "index": i,
            "label": f"モニター{i}（{m['width']}×{m['height']}{'・メイン' if primary else ''}）",
            "rect": (m["left"], m["top"], m["left"] + m["width"], m["top"] + m["height"]),
        })
    return out


def _foreground() -> tuple[int | None, str, str]:
    hwnd = user32.GetForegroundWindow()
    if not hwnd or _class_name(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return None, "デスクトップ", ""
    return hwnd, _window_title(hwnd), _process_name(hwnd)


def grab(mode: str = "window", monitor="cursor") -> Shot:
    """mode="window": 前面ウィンドウだけ / mode="screen": 画面全体。

    monitor（画面全体のとき）: "cursor"=カーソルのあるモニター, "all"=全モニター, 数字=そのモニター。
    どちらも「画面に見えているとおり」に撮る。
    """
    cx, cy = cursor_pos()
    hwnd, title, process = _foreground()
    rect, scope = None, ""
    if mode == "window":
        if hwnd and not user32.IsIconic(hwnd):
            rect = _window_rect(hwnd)
        if rect and rect[2] - rect[0] >= 8 and rect[3] - rect[1] >= 8:
            scope = "アクティブウィンドウ"
        else:
            rect = None
    if rect is None:
        if str(monitor) == "all":
            with mss.MSS() as sct:
                v = sct.monitors[0]
            rect = (v["left"], v["top"], v["left"] + v["width"], v["top"] + v["height"])
            scope = "画面全体（全モニター）"
        else:
            mons = list_monitors()
            chosen = None
            if str(monitor).isdigit():
                chosen = next((m for m in mons if m["index"] == int(monitor)), None)
            if chosen is None:
                r = _monitor_rect_at(cx, cy)
                chosen = next((m for m in mons if m["rect"] == r), {"index": "?", "rect": r})
            rect = chosen["rect"]
            scope = f"画面全体（モニター{chosen['index']}）"

    with mss.MSS() as sct:
        v = sct.monitors[0]  # 全モニターを含む仮想スクリーン
        left = max(rect[0], v["left"])
        top = max(rect[1], v["top"])
        right = min(rect[2], v["left"] + v["width"])
        bottom = min(rect[3], v["top"] + v["height"])
        raw = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    return Shot(image=img, title=title, process=process, scope=scope)


def stroke_width(size: tuple[int, int], level: int) -> int:
    """線の太さ（画像ピクセル）。level: 0=細 1=中 2=太。AI 側で縮小されても見える太さにする。"""
    factor = (1 / 420, 1 / 240, 1 / 140)[max(0, min(2, level))]
    return max(2, round(max(size) * factor))


def render_strokes(image: Image.Image, strokes: list[dict]) -> Image.Image:
    """手書きの線（[{color, width, points:[[x,y],...]}]、画像座標）を描き込んだ画像を返す。"""
    img = image.convert("RGB").copy()
    d = ImageDraw.Draw(img)
    for s in strokes:
        pts = [tuple(p) for p in s.get("points", [])]
        if not pts:
            continue
        w = int(s.get("width", 4))
        color = s.get("color", "#ff2d2d")
        r = w / 2
        if len(pts) >= 2:
            d.line(pts, fill=color, width=w, joint="curve")
        for x, y in (pts[0], pts[-1]):  # 丸い端
            d.ellipse((x - r, y - r, x + r, y + r), fill=color)
    return img
