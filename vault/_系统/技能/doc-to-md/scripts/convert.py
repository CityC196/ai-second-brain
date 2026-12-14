# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["markitdown[pdf,docx,pptx,xlsx,xls]>=0.1"]
# ///
"""PDF、PPT、Word、Excel、EPUB 转 Markdown 全文，放在原文件旁边：<原文件名>（全文）.md。

用 MarkItDown（微软，MIT）转；EPUB 转不了时用内置的简单转换。转完检查像不像扫描件、有没有乱码，像的话提示改用 fallback.py（OCR）。
它不认的老格式（doc、ppt、WPS 格式）、ODF、RTF、Kindle 电子书，改用同目录的 fallback.py。

用法（在库根目录运行；第一次会从 PyPI 装 MarkItDown，国内先设镜像，见 ../references/转换工具.md）：
  uv run _系统/技能/doc-to-md/scripts/convert.py <文件> [--out <md>] [--force]
  uv run _系统/技能/doc-to-md/scripts/convert.py --清单 <json>    一次转很多个（冷启动用）
退出码：0 转好了；2 转好了但质量可疑（看输出里的「提醒」）；1 没转成。
--清单：json 是 [[原文件, 输出文件], …]；只写纯文字、不加开头的说明；每转一个打一行
「RESULT {"src": …, "ok": true/false, "chars": 字数, "warn": [提醒…], "err": 出错原因}」，退出码恒为 0。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import re
import sys
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

SUPPORTED = {".pdf", ".pptx", ".ppt", ".docx", ".doc", ".xlsx", ".xls", ".epub", ".html", ".htm", ".csv", ".json", ".xml"}


def out_path(src: Path) -> Path:
    return src.with_name(f"{src.stem}（全文）.md")


def pdf_pages(data: bytes) -> int:
    """数 PDF 有几页（近似：数 /Type /Page 对象），数不出返回 0。"""
    return len(re.findall(rb"/Type\s*/Page(?![s\w])", data))


def quality(text: str, pages: int) -> list[str]:
    warn = []
    body = re.sub(r"\s+", "", text)
    if pages and len(body) / pages < 80:
        warn.append(f"平均每页只有 {len(body) // max(pages, 1)} 个字，像是扫描件或图片版：改用 fallback.py 做 OCR")
    cid = len(re.findall(r"\(cid:\d+\)", text))
    bad = text.count("�")
    if cid > 10 or (body and bad / len(body) > 0.01):
        warn.append("有大量乱码（字体编码没解出来）：改用 fallback.py 做 OCR")
    return warn


def fix_cjk(text: str) -> str:
    """PDF 里常把「大」「人」抽成长得一样的康熙部首字符（⼤ ⼈），换回常用字；别的字符不动。"""
    return re.sub(r"[\u2e80-\u2eff\u2f00-\u2fdf]", lambda m: unicodedata.normalize("NFKC", m[0]), text)


# ---------- EPUB 备用转换（只用标准库） ----------

class _H2M(HTMLParser):
    BLOCK = {"p", "div", "li", "br", "tr", "section", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in self.BLOCK:
            self.out.append("\n\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_md(s: str) -> str:
    p = _H2M()
    p.feed(s)
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def epub_to_md(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        container = z.read("META-INF/container.xml").decode("utf-8", "replace")
        opf_path = re.search(r'full-path="([^"]+)"', container)[1]
        opf = z.read(opf_path).decode("utf-8", "replace")
        base = PurePosixPath(opf_path).parent
        items = {m[1]: html.unescape(m[2]) for m in re.finditer(r'<item\b[^>]*\bid="([^"]+)"[^>]*\bhref="([^"]+)"', opf)}
        items.update({m[2]: html.unescape(m[1]) for m in re.finditer(r'<item\b[^>]*\bhref="([^"]+)"[^>]*\bid="([^"]+)"', opf)})
        title = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", opf, re.S)
        parts = [f"# {html.unescape(title[1]).strip()}"] if title else []
        for idref in re.findall(r'<itemref\b[^>]*\bidref="([^"]+)"', opf):
            href = items.get(idref)
            if not href:
                continue
            name = str(base / href) if str(base) != "." else href
            try:
                parts.append(html_to_md(z.read(name).decode("utf-8", "replace")))
            except KeyError:
                continue
    return "\n\n".join(p for p in parts if p.strip())


def convert(src: Path) -> tuple[str, str]:
    """返回 (Markdown, 用的工具)。"""
    try:
        from markitdown import MarkItDown  # 用到才导入，测试时不用装
        res = MarkItDown().convert(str(src))
        text = getattr(res, "markdown", None) or res.text_content
        if text and text.strip():
            return text, "MarkItDown"
        if src.suffix.lower() != ".epub":
            return text or "", "MarkItDown"
    except Exception as e:  # MarkItDown 没装上或转不了
        if src.suffix.lower() != ".epub":
            raise
        print(f"MarkItDown 转 EPUB 失败（{e}），改用内置转换")
    return epub_to_md(src), "内置 EPUB 转换"


def batch(list_file: Path) -> int:
    import json
    for src, dest in json.loads(list_file.read_text(encoding="utf-8")):
        src, dest = Path(src), Path(dest)
        res = {"src": str(src), "ok": False, "chars": 0, "warn": [], "err": ""}
        try:
            text, _ = convert(src)
            text = fix_cjk(text or "")
            pages = pdf_pages(src.read_bytes()) if src.suffix.lower() == ".pdf" else 0
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text.strip() + "\n", encoding="utf-8")
            res.update(ok=True, chars=len(re.sub(r"\s+", "", text)), warn=quality(text, pages))
        except Exception as e:  # 一个文件坏了不影响别的
            res["err"] = f"{type(e).__name__}: {str(e)[:200]}"
        print("RESULT " + json.dumps(res, ensure_ascii=False), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="文档转 Markdown")
    ap.add_argument("file", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--force", action="store_true", help="全文已经存在也重转")
    ap.add_argument("--清单", dest="batch", help="一次转很多个：json 文件，内容是 [[原文件, 输出文件], …]")
    a = ap.parse_args(argv)
    if a.batch:
        return batch(Path(a.batch))
    if not a.file:
        ap.error("要给一个文件，或用 --清单")
    src = Path(a.file)
    if not src.exists():
        print(f"找不到 {src}")
        return 1
    if src.suffix.lower() not in SUPPORTED:
        print(f"{src.suffix} 它不认：老格式、WPS 格式、ODF、RTF、Kindle 电子书改用 fallback.py；图片请用 image-ingest")
        return 1
    dest = Path(a.out) if a.out else out_path(src)
    if dest.exists() and not a.force:
        print(f"已经有全文了：{dest}（要重转加 --force）")
        return 0
    try:
        text, tool = convert(src)
    except Exception as e:
        print(f"没转成：{type(e).__name__}: {e}")
        print(f"改用：uv run _系统/技能/doc-to-md/scripts/fallback.py {src}（老格式、扫描件这类它来补）")
        return 1
    pages = pdf_pages(src.read_bytes()) if src.suffix.lower() == ".pdf" else 0
    warn = quality(text, pages)
    head = ["---", "类型: 全文", f'原文件: "[[{src.name}]]"', f"转换: {tool}", f"转换日期: {dt.date.today().isoformat()}"]
    if pages:
        head.append(f"页数: {pages}")
    head += ["---", "", f"> 由 {src.name} 自动转出的全文，只读；读书笔记另写。", "", ""]
    text = fix_cjk(text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(head) + text.strip() + "\n", encoding="utf-8")
    chars = len(re.sub(r"\s+", "", text))
    page_note = f"，{pages} 页" if pages else ""
    print(f"全文：{dest}（{chars} 字{page_note}，用 {tool}）")
    for w in warn:
        print(f"提醒：{w}")
    return 2 if warn else 0


if __name__ == "__main__":
    sys.exit(main())
