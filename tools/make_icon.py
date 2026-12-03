"""KoeShot のアイコンを描いて書き出す。色は koeshot/theme.py のテーマの "ICON"（背景・前景・録音ランプ）。

デザイン: 単色の角丸四角に、撮影枠（四隅のかぎ）と音声の波形、録音ランプ。
タイトルバーやタスクバーの小さいサイズも、大きいアイコンと同じ絵にしている。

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
    """どのサイズでも同じ絵（撮影枠・5本の波形・録音ランプ）を描く。

    タイトルバーやタスクバーで使う 32px 以下は、線と波形を実寸のピクセルの境目にそろえて描き、
    縮小してもぼやけないようにしている。
    """
    if size <= 32:
        return _draw_crisp(size, bg, fg, lamp)
    s = size * SS
    pad = round(s * 0.035)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((pad, pad, s - 1 - pad, s - 1 - pad), radius=round(s * 0.22), fill=bg)

    lw = round(s * 0.055)
    m, arm = s * 0.22, s * 0.14
    for cx, cy, dx, dy in ((m, m, 1, 1), (s - m, m, -1, 1), (m, s - m, 1, -1), (s - m, s - m, -1, -1)):
        _round_line(d, [(cx, cy + dy * arm), (cx, cy), (cx + dx * arm, cy)], lw, fg)

    heights = (0.36, 0.62, 1.0, 0.62, 0.36)
    bar_w, gap, max_h = s * 0.066, s * 0.045, s * 0.34
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = (s - total) / 2
    cy = s * 0.5
    for h in heights:
        bh = max_h * h
        d.rounded_rectangle((x, cy - bh / 2, x + bar_w, cy + bh / 2), radius=bar_w / 2, fill=fg)
        x += bar_w + gap

    r = s * 0.034
    rx, ry = s * 0.695, s * 0.305
    d.ellipse((rx - r, ry - r, rx + r, ry + r), fill=lamp)

    return img.resize((size, size), Image.LANCZOS)


def _draw_crisp(size: int, bg: str, fg: str, lamp: str) -> Image.Image:
    """小さいサイズ用。大きいアイコンと同じ構成を、実寸ピクセル単位の四角で組み立てる。"""
    s = size * SS
    px = SS

    def snap(v: float) -> int:
        return round(v / px) * px

    pad = max(px // 2, round(s * 0.035))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((pad, pad, s - 1 - pad, s - 1 - pad), radius=round(s * 0.22), fill=bg)

    # 撮影枠（四隅のかぎ）: 線の太さ・位置・長さを整数ピクセルにする
    lw = max(px, snap(s * 0.055))
    edge = snap(s * (0.17 if size <= 24 else 0.21))  # 枠の外側の位置
    arm = max(lw + px, snap(s * 0.2))  # かぎの長さ（外側から測る）
    for x0, y0, sx, sy in ((edge, edge, 1, 1), (s - edge, edge, -1, 1), (edge, s - edge, 1, -1), (s - edge, s - edge, -1, -1)):
        xs = sorted((x0, x0 + sx * arm))
        ys = sorted((y0, y0 + sy * lw))
        d.rectangle((xs[0], ys[0], xs[1] - 1, ys[1] - 1), fill=fg)  # 横
        xs = sorted((x0, x0 + sx * lw))
        ys = sorted((y0, y0 + sy * arm))
        d.rectangle((xs[0], ys[0], xs[1] - 1, ys[1] - 1), fill=fg)  # 縦

    # 波形（5本）
    heights = (0.36, 0.62, 1.0, 0.62, 0.36)
    bar_w = max(px, snap(s * 0.066))
    gap = max(px, snap(s * 0.045))
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = snap((s - total) / 2)
    cy = s / 2
    max_h = s * 0.30  # 録音ランプとぶつからないよう、大きいアイコンより少し低め
    for h in heights:
        half = max(px, snap(max_h * h / 2))
        top, bottom = snap(cy) - half, snap(cy) + half
        d.rectangle((x, top, x + bar_w - 1, bottom - 1), fill=fg)
        x += bar_w + gap

    # 録音ランプ（2ピクセル角）: 右上のかぎの内側。余裕があるサイズはかぎから1ピクセル離す
    dot = px * 2
    space = px if size >= 24 else 0
    lx = s - edge - lw - space - dot
    ly = edge + lw + space
    d.ellipse((lx, ly, lx + dot - 1, ly + dot - 1), fill=lamp)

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
