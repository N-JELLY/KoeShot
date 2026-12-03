"""KoeShot のアイコンを描いて書き出す。色は koeshot/theme.py のテーマの "ICON"（背景・前景・録音ランプ）。

デザイン: 単色の角丸四角に、撮影枠（四隅のかぎ）と音声の波形、録音ランプ。
小さいサイズ（32px 以下）は潰れないよう、枠とランプを省いて波形を太くした版を使う。

    uv run python tools/make_icon.py [テーマ名] [出力フォルダ]
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from koeshot.theme import DEFAULT, THEMES  # noqa: E402

SS = 4  # スーパーサンプリング倍率


def _round_line(d: ImageDraw.ImageDraw, pts, width: int, color) -> None:
    d.line(pts, fill=color, width=width, joint="curve")
    r = width / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def draw(size: int, bg: str, fg: str, lamp: str) -> Image.Image:
    s = size * SS
    small = size <= 32
    pad = round(s * (0.02 if small else 0.035))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((pad, pad, s - 1 - pad, s - 1 - pad), radius=round(s * 0.22), fill=bg)

    if not small:
        lw = round(s * 0.055)
        m, arm = s * 0.22, s * 0.14
        for cx, cy, dx, dy in ((m, m, 1, 1), (s - m, m, -1, 1), (m, s - m, 1, -1), (s - m, s - m, -1, -1)):
            _round_line(d, [(cx, cy + dy * arm), (cx, cy), (cx + dx * arm, cy)], lw, fg)

    heights = (0.36, 0.62, 1.0, 0.62, 0.36) if not small else (0.5, 1.0, 0.5)
    bar_w = s * (0.066 if not small else 0.15)
    gap = s * (0.045 if not small else 0.07)
    max_h = s * (0.34 if not small else 0.56)
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = (s - total) / 2
    cy = s * 0.5
    for h in heights:
        bh = max_h * h
        d.rounded_rectangle((x, cy - bh / 2, x + bar_w, cy + bh / 2), radius=bar_w / 2, fill=fg)
        x += bar_w + gap

    if not small:
        r = s * 0.034
        rx, ry = s * 0.695, s * 0.305
        d.ellipse((rx - r, ry - r, rx + r, ry + r), fill=lamp)

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "koeshot" / "assets"
    bg, fg, lamp = THEMES[name]["ICON"]
    out.mkdir(parents=True, exist_ok=True)
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    frames = {n: draw(n, bg, fg, lamp) for n in sizes}
    frames[256].save(out / "icon.ico", sizes=[(n, n) for n in sizes], append_images=[frames[n] for n in sizes if n != 256])
    draw(512, bg, fg, lamp).save(out / "icon.png")
    print(f"{name}: wrote {out / 'icon.ico'} and {out / 'icon.png'}")


if __name__ == "__main__":
    main()
