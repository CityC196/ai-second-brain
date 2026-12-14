# /// script
# requires-python = ">=3.11"
# ///
"""把读书划线导进库：一书一页，放在 阅读/《短书名》读书笔记.md。只用标准库。

用法（在库根目录运行）：
  uv run _系统/技能/highlights/scripts/highlights.py kindle <My Clippings.txt>
  uv run _系统/技能/highlights/scripts/highlights.py weread <微信读书导出的文本.txt>
  可选：--dry-run 只打印不写；--date YYYY-MM-DD 指定今天；--out <文件夹> 默认 阅读/

重复导入不会重复写：每条划线有一个块编号 ^hl-xxxxxxxx，页面里已经有的跳过。
新划线插在页面「## 划线」一节的末尾；「## 我的总结」等别的部分不动。
最后打印每本书新加了几条，你只需要看「新加」的那些去提知识候选。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


@dataclass
class Clip:
    book: str
    author: str = ""
    kind: str = "划线"          # 划线 / 笔记
    start: int | None = None    # Kindle 位置
    end: int | None = None
    page: str = ""
    date: str = ""              # YYYY-MM-DD
    text: str = ""
    note: str = ""              # 我的批注 / 想法
    chapter: str = ""
    order: int = 0

    @property
    def key(self) -> str:
        norm = re.sub(r"\s+", "", self.text)
        return "hl-" + hashlib.sha1(f"{self.book}\n{norm}".encode("utf-8")).hexdigest()[:8]


@dataclass
class Book:
    title: str
    author: str = ""
    source: str = ""
    clips: list[Clip] = field(default_factory=list)


# ---------- Kindle ----------

KINDLE_SEP = "=========="
ZH_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
EN_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                         "september", "october", "november", "december"], 1)}
EN_DATE = re.compile(r"([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})")
EN_DATE2 = re.compile(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})")


def parse_date(s: str) -> str:
    m = ZH_DATE.search(s)
    if m:
        return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = EN_DATE.search(s)
    if m and m[1].lower() in EN_MONTHS:
        return f"{int(m[3]):04d}-{EN_MONTHS[m[1].lower()]:02d}-{int(m[2]):02d}"
    m = EN_DATE2.search(s)
    if m and m[2].lower() in EN_MONTHS:
        return f"{int(m[3]):04d}-{EN_MONTHS[m[2].lower()]:02d}-{int(m[1]):02d}"
    return ""


def split_title(line: str) -> tuple[str, str]:
    """「书名 (作者)」→ (书名, 作者)。全角括号也认。"""
    line = line.replace("﻿", "").strip()
    m = re.match(r"^(.*?)\s*[（(]([^()（）]*)[)）]\s*$", line)
    if m and m[1].strip():
        return m[1].strip(), m[2].strip()
    return line, ""


def parse_kindle_meta(line: str) -> tuple[str, int | None, int | None, str, str]:
    """返回 (类别, 起, 止, 页码, 日期)。类别：划线 / 笔记 / 书签 / 其他。"""
    low = line.lower()
    if "书签" in line or "bookmark" in low:
        kind = "书签"
    elif "笔记" in line or "note" in low:
        kind = "笔记"
    elif "标注" in line or "highlight" in low:
        kind = "划线"
    else:
        kind = "其他"
    start = end = None
    m = re.search(r"(?:位置|location|loc\.)\s*#?\s*(\d+)(?:\s*-\s*(\d+))?", line, re.I)
    if m:
        start = int(m[1])
        end = int(m[2]) if m[2] else start
        if end < start and m[2]:  # 「Loc. 180-82」这种省略写法
            end = int(str(start)[: len(str(start)) - len(m[2])] + m[2])
    page = ""
    m = re.search(r"第\s*(\d+)\s*页|page\s+(\d+)", line, re.I)
    if m:
        page = m[1] or m[2]
    date_part = line.split("|")[-1]
    return kind, start, end, page, parse_date(date_part)


def parse_kindle(text: str) -> list[Book]:
    books: dict[str, Book] = {}
    notes: list[Clip] = []
    order = 0
    for raw in text.replace("\r\n", "\n").split(KINDLE_SEP):
        lines = [ln.replace("﻿", "") for ln in raw.strip("\n").split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        if len(lines) < 2:
            continue
        title, author = split_title(lines[0])
        kind, start, end, page, date = parse_kindle_meta(lines[1])
        body = "\n".join(lines[2:]).strip()
        if kind in ("书签", "其他") or not body:
            continue
        order += 1
        book = books.setdefault(title, Book(title, author, "Kindle"))
        clip = Clip(title, author, kind, start, end, page, date, body, order=order)
        if kind == "笔记":
            notes.append(clip)
        else:
            book.clips.append(clip)
    for b in books.values():
        b.clips = dedupe_kindle(b.clips)
    for n in notes:  # 笔记挂到位置对得上的划线上
        target = next((c for c in books[n.book].clips if n.start is not None and c.start is not None
                       and c.start <= n.start <= (c.end or c.start)), None)
        if target:
            target.note = (target.note + "\n" + n.text).strip() if target.note else n.text
        else:
            books[n.book].clips.append(n)
    for b in books.values():
        b.clips.sort(key=lambda c: (c.start if c.start is not None else 10 ** 9, c.order))
    return [b for b in books.values() if b.clips]


EDGE_PUNCT = "。.，,！!？?；;：:、\"'“”‘’（）()…—-"


def _core(text: str) -> str:
    """比较用：去掉空白和两头的标点（改划线时常常多选或少选一个句号）。"""
    return re.sub(r"\s+", "", text).strip(EDGE_PUNCT)


def dedupe_kindle(clips: list[Clip]) -> list[Clip]:
    """改过的划线 Kindle 会留下旧版本：位置重叠、文字互相包含的，只留最后加的那条。"""
    keep: list[Clip] = []
    for c in sorted(clips, key=lambda c: c.order):
        norm_c = _core(c.text)
        drop = []
        for k in keep:
            norm_k = _core(k.text)
            if c.start is None or k.start is None:
                same = norm_c == norm_k
            else:
                overlap = c.start <= (k.end or k.start) and k.start <= (c.end or c.start)
                same = overlap and bool(norm_c) and bool(norm_k) and (norm_c in norm_k or norm_k in norm_c)
            if same:
                drop.append(k)
        keep = [k for k in keep if k not in drop] + [c]
    return keep


# ---------- 微信读书 ----------

def parse_weread(text: str) -> list[Book]:
    """微信读书「导出笔记」复制出来的文本（推断的格式）：
    《书名》 / 作者 / N个笔记 / ◆ 章节 / >> 划线 / 2024/01/02发表想法 + 想法 + 原文：划线。认不出的行跳过。"""
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("﻿", "").split("\n")]
    title = author = ""
    chapter = ""
    clips: list[Clip] = []
    i, order = 0, 0
    head = [ln.strip() for ln in lines if ln.strip()][:3]
    if head and re.fullmatch(r"《.+》", head[0]):
        title = head[0][1:-1]
        if len(head) > 1 and not re.search(r"\d+\s*个笔记|^◆|^>>", head[1]):
            author = head[1]
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("◆"):
            chapter = s.lstrip("◆").strip()
        elif s.startswith(">>"):
            buf = [s[2:].strip()]
            while i + 1 < len(lines) and lines[i + 1].strip() and not re.match(r"^\s*(◆|>>|\d{4}/\d{1,2}/\d{1,2}\s*发表想法)", lines[i + 1]):
                i += 1
                buf.append(lines[i].strip())
            order += 1
            clips.append(Clip(title, author, "划线", text="\n".join(buf).strip(), chapter=chapter, order=order))
        else:
            m = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})\s*发表想法", s)
            if m:
                date = f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
                note, orig = [], []
                while i + 1 < len(lines) and not re.match(r"^\s*(◆|>>|\d{4}/\d{1,2}/\d{1,2}\s*发表想法)", lines[i + 1]):
                    i += 1
                    t = lines[i].strip()
                    if t.startswith("原文：") or t.startswith("原文:"):
                        orig.append(t[3:].strip())
                    elif orig:
                        if t:
                            orig.append(t)
                    elif t:
                        note.append(t)
                order += 1
                orig_text = "\n".join(orig).strip()
                hit = next((c for c in clips if orig_text and re.sub(r"\s+", "", c.text) == re.sub(r"\s+", "", orig_text)), None)
                if hit:
                    hit.note = "\n".join(note)
                    hit.date = hit.date or date
                elif orig_text:
                    clips.append(Clip(title, author, "划线", date=date, text=orig_text, note="\n".join(note), chapter=chapter, order=order))
                elif note:
                    clips.append(Clip(title, author, "笔记", date=date, text="\n".join(note), chapter=chapter, order=order))
        i += 1
    if not title or not clips:
        return []
    return [Book(title, author, "微信读书", clips)]


# ---------- 写页面 ----------

BAD = '<>:"/\\|?*~#^[]'


def short_title(title: str) -> str:
    t = title
    while True:
        t2 = re.sub(r"\s*[【(（\[][^】)）\]]*[】)）\]]\s*$", "", t).strip()
        if t2 == t or not t2:
            break
        t = t2
    for sep in ("：", ":", " - ", "——"):
        if sep in t and len(t.split(sep)[0].strip()) >= 2:
            t = t.split(sep)[0].strip()
            break
    t = "".join("_" if ch in BAD or ord(ch) < 32 else ch for ch in t).strip(" .")
    return t[:40] or "未命名"


def render_clip(c: Clip) -> str:
    quote = "\n".join("> " + ln if ln else ">" for ln in c.text.split("\n"))
    if c.kind == "笔记":
        quote = "> **我的笔记**（没对上划线）\n" + quote
    if c.note:
        quote += "\n>\n" + "\n".join("> " + (f"**我的批注**：{ln}" if j == 0 else ln) for j, ln in enumerate(c.note.split("\n")))
    meta = []
    if c.page:
        meta.append(f"第 {c.page} 页")
    if c.start is not None:
        meta.append(f"位置 #{c.start}" + (f"-{c.end}" if c.end and c.end != c.start else ""))
    if c.date:
        meta.append(c.date)
    meta_line = " · ".join(meta) if meta else "　"
    return f"{quote}\n\n{meta_line} ^{c.key}\n"


def yaml_str(v: str) -> str:
    """frontmatter 的值：带冒号、引号、开头是特殊符号的加双引号。"""
    if not v or re.search(r":\s|^[\s\-?:,\[\]{}#&*!|>'\"%@`]|\s$|#", v):
        return json.dumps(v, ensure_ascii=False)
    return v


def find_page(out_dir: Path, book: Book) -> Path:
    if out_dir.exists():
        for p in out_dir.rglob("*.md"):
            try:
                head = p.read_text(encoding="utf-8", errors="replace")[:600]
            except OSError:
                continue
            if any(re.search(r"^书名:\s*" + re.escape(t) + r"\s*$", head, re.M) for t in (book.title, yaml_str(book.title))):
                return p
    return out_dir / f"《{short_title(book.title)}》读书笔记.md"


def new_page(book: Book, today: str) -> str:
    return (f"---\n类型: 书\n书名: {yaml_str(book.title)}\n作者: {yaml_str(book.author)}\n来源: {book.source}\n建页: {today}\n更新: {today}\n---\n"
            f"# 《{short_title(book.title)}》读书笔记\n\n"
            f"## 我的总结\n\n（这一节是你自己的，AI 不改。）\n\n## 划线\n\n")


def merge(page_text: str, clips: list[Clip], today: str) -> tuple[str, list[Clip]]:
    have = set(re.findall(r"\^(hl-[0-9a-f]{8})", page_text))
    fresh = [c for c in clips if c.key not in have]
    seen: set[str] = set()
    fresh = [c for c in fresh if not (c.key in seen or seen.add(c.key))]
    if not fresh:
        return page_text, []
    lines = page_text.split("\n")
    try:
        start = next(i for i, ln in enumerate(lines) if re.match(r"^##\s+划线\s*$", ln))
    except StopIteration:
        lines += ["", "## 划线", ""]
        start = len(lines) - 2
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^##\s+\S", lines[i])), len(lines))
    section = lines[start:end]
    last_chapter = next((ln[4:].strip() for ln in reversed(section) if ln.startswith("### ")), None)
    block: list[str] = []
    for c in fresh:
        if c.chapter and c.chapter != last_chapter:
            block += [f"### {c.chapter}", ""]
            last_chapter = c.chapter
        block += render_clip(c).split("\n")
    while section and not section[-1].strip():
        section.pop()
    new = lines[:start] + section + [""] + block + lines[end:]
    text = "\n".join(new)
    text = re.sub(r"^更新:.*$", f"更新: {today}", text, count=1, flags=re.M)
    return text.rstrip("\n") + "\n", fresh


def import_books(books: list[Book], out_dir: Path, today: str, dry: bool = False) -> list[tuple[Path, list[Clip], int]]:
    result = []
    for b in books:
        path = find_page(out_dir, b)
        text = path.read_text(encoding="utf-8") if path.exists() else new_page(b, today)
        merged, fresh = merge(text, b.clips, today)
        if fresh and not dry:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(merged, encoding="utf-8")
        result.append((path, fresh, len(b.clips)))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="读书划线导入")
    ap.add_argument("source", choices=["kindle", "weread"])
    ap.add_argument("file")
    ap.add_argument("--out", help="写到哪个文件夹，默认 阅读/")
    ap.add_argument("--date", help="今天的日期 YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    vault = vault_root()
    raw = Path(a.file).read_bytes()
    text = next((raw.decode(enc) for enc in ("utf-8-sig", "gb18030") if _try(raw, enc)), raw.decode("utf-8", "replace"))
    books = parse_kindle(text) if a.source == "kindle" else parse_weread(text)
    if not books:
        print("一条划线都没认出来：文件格式可能和脚本想的不一样，请直接读这份文件手工整理。")
        return 2
    today = a.date or dt.date.today().isoformat()
    out = Path(a.out) if a.out else vault / "阅读"
    total = 0
    for path, fresh, n_all in import_books(books, out, today, a.dry_run):
        rel = path.relative_to(vault).as_posix() if path.is_relative_to(vault) else str(path)
        print(f"{'（试运行）' if a.dry_run else ''}{rel}：新加 {len(fresh)} 条，文件里认出 {n_all} 条")
        for c in fresh[:30]:
            one = re.sub(r"\s+", " ", c.text)
            print(f"  ^{c.key} {one[:60]}{'…' if len(one) > 60 else ''}{'（有批注）' if c.note else ''}")
        if len(fresh) > 30:
            print(f"  ……还有 {len(fresh) - 30} 条，见页面末尾")
        total += len(fresh)
    print(f"共新加 {total} 条划线")
    return 0


def _try(raw: bytes, enc: str) -> bool:
    try:
        raw.decode(enc)
        return True
    except UnicodeDecodeError:
        return False


if __name__ == "__main__":
    sys.exit(main())
