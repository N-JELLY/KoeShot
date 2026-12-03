"""設定ファイル (config.json) の読み書き。"""
from __future__ import annotations

import json
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "config.json"

DEFAULTS: dict = {
    # 押している間だけ録音するキー。例: "f9", "ctrl+shift+space", "pause", "xbutton1"(マウスの戻るボタン)
    "hotkey": "f9",
    # 配色: "graphite"（グラファイト）/ "sumi"（墨と朱）/ "teal"（白とティール）/ "amber"（アンバー）
    "theme": "graphite",
    # セッション（スクショ・音声・feedback.md）の保存先。相対パスはこのツールのフォルダ基準
    "output_dir": "sessions",
    # 撮影範囲: "window"=アクティブウィンドウ / "screen"=画面全体
    "capture_mode": "window",
    # 画面全体のときのモニター: "cursor"=カーソルのある画面 / "all"=全モニター / 1,2,...=そのモニター
    "capture_monitor": "cursor",
    # faster-whisper のモデル名（CPU で動かす）。
    # 文字起こしが追いつかない PC では "small" にすると数倍速くなる（精度は下がる）
    "model": "large-v3-turbo",
    # 文字起こしに使うスレッド数。増やすと速いが、他の作業が重くなる
    "cpu_threads": 4,
    "language": "ja",
    # 認識させたい固有名詞・専門用語（Whisper のヒントになる）
    "vocabulary": "Unity, Blender, Unreal Engine, XRift, React, Three.js, コンポーネント, マテリアル, テクスチャ, ボタン, ヒエラルキー, インスペクター",
    # 録音開始・終了の合図音
    "beep": True,
    # この秒数より短い押下は「スクショだけ」として扱う（音声認識しない）
    "min_voice_seconds": 0.4,
    "max_record_seconds": 180,
    # マイク。null なら既定のデバイス。名前の一部か番号で指定
    "input_device": None,
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
        except Exception as e:  # 壊れた設定でも起動はする
            print(f"[config] config.json を読めませんでした: {e}")
    else:
        save(cfg)
    return cfg


def save(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def output_dir(cfg: dict) -> Path:
    p = Path(cfg.get("output_dir") or "sessions")
    if not p.is_absolute():
        p = APP_DIR / p
    p.mkdir(parents=True, exist_ok=True)
    return p
