"""1回分の指摘のまとまり（セッション）の保存と、AI 向け feedback.md の書き出し。"""
from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

ENTRIES_FILE = "entries.json"
FEEDBACK_FILE = "feedback.md"


@dataclass
class Entry:
    id: int
    time: str
    title: str
    process: str
    image: str  # AI に渡す画像（手書きの線を描き込み済み）
    raw_image: str  # 元画像
    audio: str = ""
    duration: float = 0.0
    size: list[int] = field(default_factory=list)
    text: str = ""
    # recording / transcribing / done / no_voice / error
    status: str = "recording"
    scope: str = ""  # 撮影範囲の説明
    # 手書きの線 [{color, width, points:[[x,y],...]}]（画像座標）。描き直せるよう元データを残す
    strokes: list[dict] = field(default_factory=list)


class Session:
    def __init__(self, path: Path, entries: list[Entry] | None = None, sent_at: str = ""):
        self.path = path
        self.entries: list[Entry] = entries or []
        self.sent_at = sent_at
        self.lock = threading.RLock()

    # ---- 作成・読み込み -------------------------------------------------
    @classmethod
    def create(cls, base: Path) -> "Session":
        name = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = base / name
        i = 2
        while path.exists():
            path = base / f"{name}-{i}"
            i += 1
        (path / "raw").mkdir(parents=True)
        s = cls(path)
        s.save()
        return s

    @classmethod
    def load(cls, path: Path) -> "Session":
        data = json.loads((path / ENTRIES_FILE).read_text(encoding="utf-8"))
        known = set(Entry.__dataclass_fields__)
        entries = [Entry(**{k: v for k, v in e.items() if k in known}) for e in data.get("entries", [])]
        for e in entries:  # 途中で落ちた項目
            if e.status in ("recording", "transcribing") and not e.text:
                e.status = "error"
        return cls(path, entries, data.get("sent_at", ""))

    @classmethod
    def latest_unsent(cls, base: Path) -> "Session | None":
        for d in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True):
            if (d / ENTRIES_FILE).exists():
                try:
                    s = cls.load(d)
                except Exception:
                    continue
                return s if (s.entries and not s.sent_at) else None
        return None

    # ---- 操作 -----------------------------------------------------------
    def next_id(self) -> int:
        with self.lock:
            return max((e.id for e in self.entries), default=0) + 1

    def add(self, entry: Entry) -> None:
        with self.lock:
            self.entries.append(entry)
            self.entries.sort(key=lambda e: e.id)
            self.save()

    def get(self, entry_id: int) -> Entry | None:
        with self.lock:
            return next((e for e in self.entries if e.id == entry_id), None)

    def update(self, entry_id: int, **changes) -> Entry | None:
        with self.lock:
            e = self.get(entry_id)
            if e:
                for k, v in changes.items():
                    setattr(e, k, v)
                self.save()
            return e

    def remove(self, entry_id: int) -> None:
        with self.lock:
            e = self.get(entry_id)
            if not e:
                return
            self.entries.remove(e)
            for name in (e.image, e.raw_image, e.audio):
                if name:
                    (self.path / name).unlink(missing_ok=True)
            self.save()

    def busy_count(self) -> int:
        with self.lock:
            return sum(1 for e in self.entries if e.status in ("recording", "transcribing"))

    def save(self) -> None:
        with self.lock:
            data = {"sent_at": self.sent_at, "entries": [asdict(e) for e in self.entries]}
            tmp = self.path / (ENTRIES_FILE + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path / ENTRIES_FILE)

    # ---- AI 向けの書き出し ------------------------------------------------
    def write_feedback(self) -> Path:
        with self.lock:
            entries = list(self.entries)
            now = datetime.now()
            lines = [
                "# 修正指示リスト",
                "",
                f"- 作成: {now:%Y-%m-%d %H:%M}",
                f"- 件数: {len(entries)}件",
                f"- フォルダ: `{self.path}`",
                "",
                "## このファイルの読み方",
                "",
                "- 各項目は、人間がアプリの画面を見ながら口頭で伝えた修正指示です。「スクリーンショット」と「指示（音声認識の文字起こし）」が1組になっています。",
                "- スクリーンショットに描かれた線や丸は、人間が後から手書きで書き込んだ印です。指示の中の「ここ」「これ」「この辺」は、その印の場所を指していることが多いです。",
                "- 指示は音声認識なので誤変換があり得ます。画面と文脈から意図を汲み取ってください。どうしても判断できない項目は、推測で進めずに質問してください。",
                "- **作業の前に、各項目の画像ファイルを必ず開いて確認してください。** 書き込みのない元画像は `raw/` にあります。",
                "- 項目は撮影した順に並んでいます。後の項目が前の項目を訂正している場合は、後の指示を優先してください。",
                "",
                "---",
                "",
            ]
            for n, e in enumerate(entries, 1):
                t = e.time[11:19] if len(e.time) >= 19 else e.time
                text = e.text.strip()
                if not text:
                    text = "（音声なし：画面のみ。前後の項目や画像から意図を読み取ってください）"
                window_label = "画面" if e.scope.startswith("アクティブ") or not e.scope else "前面のウィンドウ"
                lines += [
                    f"## {n}. {_short_title(e.title)}",
                    "",
                    f"- {window_label}: {e.title or '(タイトルなし)'}" + (f"  (`{e.process}`)" if e.process else ""),
                ]
                if e.scope:
                    lines.append(f"- 撮影範囲: {e.scope}")
                lines += [
                    f"- 時刻: {t}",
                    f"- 画像: `{self.path / e.image}`" + ("（手書きの書き込みあり）" if e.strokes else ""),
                ]
                lines += [
                    "",
                    "**指示:**",
                    "",
                    *[f"> {ln}" for ln in text.splitlines()],
                    "",
                    f"![{n}]({e.image})",
                    "",
                ]
            out = self.path / FEEDBACK_FILE
            out.write_text("\n".join(lines), encoding="utf-8")
            return out

    def prompt_text(self) -> str:
        md = self.path / FEEDBACK_FILE
        return (
            f"スクリーンショット付きの修正指示を{len(self.entries)}件まとめました。\n"
            f"次のファイルを読み、そこに載っている画像もすべて開いて確認してから、各指示に沿って修正してください。\n"
            f"{md}"
        )

    def plain_text(self) -> str:
        """画像を別途貼る AI 向けの、指示テキストだけの版。"""
        with self.lock:
            out = ["以下は画面を見ながら伝えた修正指示です（音声認識の文字起こし）。番号は添付画像の順番です。", ""]
            for n, e in enumerate(self.entries, 1):
                out.append(f"{n}. [{_short_title(e.title)}] {e.text.strip() or '（音声なし）'}")
            return "\n".join(out)

    def mark_sent(self) -> None:
        with self.lock:
            self.sent_at = datetime.now().isoformat(timespec="seconds")
            self.save()


def _short_title(title: str) -> str:
    title = (title or "").strip() or "画面"
    return title if len(title) <= 40 else title[:39] + "…"
