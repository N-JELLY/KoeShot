"""1回分の指摘のまとまり（セッション）の保存と、AI 向け feedback.md・他の人に渡すパッケージ（zip）の書き出し。"""
from __future__ import annotations

import json
import re
import threading
import zipfile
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
            for name in (e.image, e.raw_image):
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
    def _feedback_text(self, portable: bool) -> str:
        """feedback.md の本文。portable=True は他の人に渡すパッケージ用で、この PC の場所（絶対パス）を書かない。"""
        entries = list(self.entries)
        now = datetime.now()
        has_strokes = any(e.strokes for e in entries)
        lines = [
            "# 修正指示リスト",
            "",
            f"- 作成: {now:%Y-%m-%d %H:%M}",
            f"- 件数: {len(entries)}件",
        ]
        if not portable:
            lines.append(f"- フォルダ: `{self.path}`")
        lines.append("")
        if portable:
            lines += [
                "## このパッケージについて",
                "",
                "KoeShot で作った修正指示です。各項目のスクリーンショットは、このファイルと同じフォルダに入っています。",
                "AI（Claude Code など）に渡すときは、このフォルダを開いた状態で「feedback.md を読み、画像もすべて確認してから修正してください」と頼んでください。",
                "",
            ]
        if portable:
            raw_note = " 手書きの書き込みがある項目は、書き込みのない元画像も `raw/` に入っています。" if has_strokes else ""
        else:
            raw_note = " 書き込みのない元画像は `raw/` にあります。"
        lines += [
            "## このファイルの読み方",
            "",
            "- 各項目は、人間がアプリの画面を見ながら口頭で伝えた修正指示です。「スクリーンショット」と「指示（音声認識の文字起こし）」が1組になっています。",
            "- スクリーンショットに描かれた線や丸は、人間が後から手書きで書き込んだ印です。指示の中の「ここ」「これ」「この辺」は、その印の場所を指していることが多いです。",
            "- 指示は音声認識なので誤変換があり得ます。画面と文脈から意図を汲み取ってください。どうしても判断できない項目は、推測で進めずに質問してください。",
            "- **作業の前に、各項目の画像ファイルを必ず開いて確認してください。**" + raw_note,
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
            # ほかの人に渡すときは、ウィンドウのタイトルに入っているユーザーフォルダの場所も伏せる
            title = _hide_home(e.title) if portable else e.title
            lines += [
                f"## {n}. {_short_title(title)}",
                "",
                f"- {window_label}: {title or '(タイトルなし)'}" + (f"  (`{e.process}`)" if e.process else ""),
            ]
            if e.scope:
                lines.append(f"- 撮影範囲: {e.scope}")
            image = e.image if portable else str(self.path / e.image)
            lines += [
                f"- 時刻: {t}",
                f"- 画像: `{image}`" + ("（手書きの書き込みあり）" if e.strokes else ""),
            ]
            if portable and e.strokes:
                lines.append(f"- 元画像（書き込みなし）: `{e.raw_image}`")
            lines += [
                "",
                "**指示:**",
                "",
                *[f"> {ln}" for ln in text.splitlines()],
                "",
                f"![{n}]({e.image})",
                "",
            ]
        return "\n".join(lines)

    def write_feedback(self) -> Path:
        with self.lock:
            out = self.path / FEEDBACK_FILE
            out.write_text(self._feedback_text(portable=False), encoding="utf-8")
            return out

    def export_package(self, dest: Path) -> Path:
        """他の人に渡せるよう、指示（feedback.md）と画像を1つの zip にまとめる。

        zip の中はフォルダ1つ（zip と同じ名前）に、feedback.md と各項目の画像を入れる。
        元画像（raw/）は、手書きの書き込みがある項目だけ入れる。この PC の場所（絶対パス）は書かない。
        """
        dest = Path(dest)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_name(dest.name + ".zip")
        dest.parent.mkdir(parents=True, exist_ok=True)
        top = dest.stem
        with self.lock:
            text = self._feedback_text(portable=True)
            names = []
            for e in self.entries:
                names.append(e.image)
                if e.strokes:
                    names.append(e.raw_image)
        tmp = dest.with_name(dest.name + ".tmp")
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"{top}/{FEEDBACK_FILE}", text)
                for name in names:
                    src = self.path / name
                    if src.exists():
                        # PNG はもう圧縮されているので、そのまま入れる
                        z.write(src, f"{top}/{name}", compress_type=zipfile.ZIP_STORED)
            tmp.replace(dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return dest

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


def _hide_home(text: str) -> str:
    """文字列の中のユーザーフォルダの場所（C:\\Users\\名前 など）を「~」に置き換える。ほかの人に渡すパッケージ用。"""
    home = str(Path.home())
    for h in {home, home.replace("\\", "/")}:
        text = re.sub(re.escape(h), "~", text, flags=re.IGNORECASE)
    return text
