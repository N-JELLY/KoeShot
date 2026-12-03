"""配色（テーマ）。config.json の "theme" で切り替える。アイコンの色もここから取る。"""
from __future__ import annotations

THEMES: dict[str, dict] = {
    # 墨と朱：明るい紙の色に墨の文字、アクセントは朱
    "sumi": {
        "label": "墨と朱", "mode": "light",
        "BG": "#f4f2ed", "SURFACE": "#ebe8e1", "PANEL": "#ffffff", "HOVER": "#f1eee8", "INPUT": "#f7f5f1",
        "BORDER": "#dbd6cc", "TEXT": "#1e1c19", "MUTED": "#6e685e", "SUBTLE": "#a29b8f",
        "ACCENT": "#cf4a2d", "ACCENT_H": "#b83f25", "ACCENT_TEXT": "#ffffff", "ACCENT_SOFT": "#b8442b",
        "SEG": "#dfdad0", "SEG_ON": "#ffffff", "SUCCESS": "#2e7d4f", "WARN": "#a86b12", "DANGER": "#c0392b",
        "ICON": ("#1e1c19", "#f4f2ed", "#e0533a"),
    },
    # 白とティール：白地に深い青緑。落ち着いた業務ツール
    "teal": {
        "label": "白とティール", "mode": "light",
        "BG": "#f3f5f6", "SURFACE": "#e8edef", "PANEL": "#ffffff", "HOVER": "#edf2f3", "INPUT": "#f6f8f9",
        "BORDER": "#d3dcdf", "TEXT": "#142229", "MUTED": "#5a6c75", "SUBTLE": "#95a5ac",
        "ACCENT": "#0e7a72", "ACCENT_H": "#0a655e", "ACCENT_TEXT": "#ffffff", "ACCENT_SOFT": "#0b6e67",
        "SEG": "#d9e1e4", "SEG_ON": "#ffffff", "SUCCESS": "#1f8a5b", "WARN": "#a86b12", "DANGER": "#c0392b",
        "ICON": ("#0e7a72", "#ffffff", "#ff8a73"),
    },
    # グラファイト：色味のない濃いグレーに青。エディタのような見た目
    "graphite": {
        "label": "グラファイト", "mode": "dark",
        "BG": "#18191b", "SURFACE": "#1f2023", "PANEL": "#202124", "HOVER": "#2a2b2f", "INPUT": "#1b1c1e",
        "BORDER": "#2f3034", "TEXT": "#e3e3e5", "MUTED": "#9b9ca2", "SUBTLE": "#65666c",
        "ACCENT": "#4c8bf5", "ACCENT_H": "#3d79e0", "ACCENT_TEXT": "#ffffff", "ACCENT_SOFT": "#7aa7f7",
        "SEG": "#26272b", "SEG_ON": "#3a3b40", "SUCCESS": "#4fb37a", "WARN": "#d9a441", "DANGER": "#e5675f",
        "ICON": ("#2b2d31", "#e8e8ea", "#ff5a4f"),
    },
    # アンバー：暖かい黒に琥珀色。録音機材のような雰囲気
    "amber": {
        "label": "アンバー", "mode": "dark",
        "BG": "#171512", "SURFACE": "#1e1b17", "PANEL": "#201d19", "HOVER": "#2a2621", "INPUT": "#1a1815",
        "BORDER": "#322d27", "TEXT": "#ebe5da", "MUTED": "#a2978a", "SUBTLE": "#6d655b",
        "ACCENT": "#e9a23b", "ACCENT_H": "#d58f2a", "ACCENT_TEXT": "#1b1409", "ACCENT_SOFT": "#efb562",
        "SEG": "#26231e", "SEG_ON": "#3d372f", "SUCCESS": "#8fbf6a", "WARN": "#e9a23b", "DANGER": "#e5675f",
        "ICON": ("#e9a23b", "#1b1409", "#b3261e"),
    },
}
DEFAULT = "graphite"

# いま使っているテーマ（apply() で切り替える）
T: dict = dict(THEMES[DEFAULT])


def apply(name: str | None) -> str:
    key = name if name in THEMES else DEFAULT
    T.clear()
    T.update(THEMES[key])
    return key
