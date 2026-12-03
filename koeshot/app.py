"""KoeShot の起動。ホットキー → 撮影＋録音 → 保存 → 文字起こし → 一覧 → まとめて AI へ。

処理の流れは controller.py、画面は ui.py。
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import tkinter as tk
from ctypes import wintypes
from datetime import datetime
from tkinter import messagebox

from . import config
from .capture import enable_dpi_awareness
from .ui import App, create_root

__all__ = ["App", "create_root", "main"]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_MUTEX = None


def _single_instance() -> bool:
    global _MUTEX
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\KoeShot_single_instance")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def _restart() -> None:
    """二重起動の目印を外してから、同じ Python で KoeShot を起動し直す。"""
    if _MUTEX:
        kernel32.CloseHandle(_MUTEX)
    subprocess.Popen([sys.executable, "-m", "koeshot"], cwd=str(config.APP_DIR))
    print("[app] 再起動します")


def main() -> None:
    if sys.stdout is None:  # pythonw で起動したときはログをファイルへ
        log = open(config.APP_DIR / "koeshot.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 起動 =====")
    enable_dpi_awareness()  # 画面を作る前に（座標を物理ピクセルで扱うため）
    if not _single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("KoeShot", "KoeShot はすでに起動しています。")
        return
    cfg = config.load()
    root = create_root(cfg.get("theme"))
    app = App(root, cfg)
    root.mainloop()
    if app.restart_requested:
        _restart()


if __name__ == "__main__":
    main()
