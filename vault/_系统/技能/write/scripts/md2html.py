# /// script
# requires-python = ">=3.11"
# ///
"""把一篇 Markdown 排成 HTML（公众号 / 简历 / 普通），可选再打成 PDF。只用标准库；PDF 借本机的 Chrome 或 Edge。

用法（在库根目录运行）：
  md2html.py <文章.md> --style wechat          公众号：样式全写在标签上，粘进公众号编辑器不丢；外链改成文末「参考链接」
  md2html.py <简历.md> --style resume --pdf    简历：A4 版式，再用 Chrome/Edge 打成 PDF（放在 md 旁边）
  md2html.py <文.md> [--out x.html] [--pdf-out x.pdf]
HTML 默认写到 _系统/缓存/排版/（随时能从 Markdown 重新生成，不进库）。打开后全选复制，粘进公众号后台。
草稿里的「〔来自 [[笔记]]〕」出处标记和 %%注释%% 排版时去掉。
支持：标题、段落、粗体、斜体、行内代码、代码块、引用、有序和无序列表（可嵌套）、表格、分隔线、链接、图片、[[双链]]（变成纯文字）。
"""
from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

WECHAT = {
    "body": "font-size:16px;line-height:1.8;color:#222;letter-spacing:0.5px;padding:0 4px;",
    "h1": "font-size:22px;font-weight:bold;margin:1.2em 0 0.8em;color:#111;",
    "h2": "font-size:19px;font-weight:bold;margin:1.6em 0 0.8em;padding-left:10px;border-left:4px solid #2f6feb;color:#111;",
    "h3": "font-size:17px;font-weight:bold;margin:1.4em 0 0.6em;color:#111;",
    "h4": "font-size:16px;font-weight:bold;margin:1.2em 0 0.5em;",
    "p": "margin:0 0 1em;text-align:justify;",
    "blockquote": "margin:1em 0;padding:0.6em 1em;border-left:3px solid #c9d1d9;background:#f6f8fa;color:#444;",
    "ul": "margin:0 0 1em;padding-left:1.4em;", "ol": "margin:0 0 1em;padding-left:1.6em;",
    "li": "margin:0.3em 0;",
    "code": "font-family:Menlo,Consolas,monospace;font-size:14px;background:#f2f3f5;padding:2px 4px;border-radius:3px;",
    "pre": "font-family:Menlo,Consolas,monospace;font-size:13px;line-height:1.6;background:#f6f8fa;padding:12px;border-radius:4px;overflow-x:auto;white-space:pre;",
    "table": "border-collapse:collapse;width:100%;margin:1em 0;font-size:14px;",
    "th": "border:1px solid #d0d7de;padding:6px 8px;background:#f6f8fa;font-weight:bold;",
    "td": "border:1px solid #d0d7de;padding:6px 8px;",
    "hr": "border:none;border-top:1px solid #e5e5e5;margin:1.6em 0;",
    "img": "max-width:100%;display:block;margin:1em auto;",
    "strong": "font-weight:bold;color:#111;", "em": "font-style:italic;",
    "a": "color:#2f6feb;text-decoration:none;", "sup": "color:#2f6feb;font-size:12px;",
}

RESUME_CSS = """
@page { size: A4; margin: 14mm 16mm; }
body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif; font-size: 10.5pt;
       line-height: 1.55; color: #1a1a1a; max-width: 780px; margin: 24px auto; }
h1 { font-size: 20pt; margin: 0 0 4px; } h1 + p { color: #333; margin: 0 0 10px; }
h2 { font-size: 12pt; border-bottom: 1.5px solid #1a1a1a; padding-bottom: 2px; margin: 14px 0 6px; }
h3 { font-size: 10.5pt; margin: 8px 0 2px; } p { margin: 2px 0 6px; }
ul { margin: 2px 0 6px; padding-left: 18px; } li { margin: 1px 0; }
a { color: #1a1a1a; } table { border-collapse: collapse; width: 100%; } td, th { padding: 2px 4px; text-align: left; }
hr { border: none; border-top: 1px solid #ccc; } code { font-family: Menlo, Consolas, monospace; }
@media print { body { margin: 0; max-width: none; } }
"""

PLAIN_CSS = """body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; line-height: 1.75; max-width: 720px;
margin: 32px auto; padding: 0 16px; color: #222; } pre { background: #f6f8fa; padding: 12px; overflow-x: auto; }
blockquote { border-left: 3px solid #ccc; margin: 1em 0; padding: 0 1em; color: #444; } table { border-collapse: collapse; }
td, th { border: 1px solid #ddd; padding: 4px 8px; } img { max-width: 100%; }"""


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


class Renderer:
    def __init__(self, style: str):
        self.style = style
        self.links: list[str] = []

    def tag(self, name: str, inner: str = "", attrs: str = "", void: bool = False) -> str:
        st = f' style="{WECHAT[name]}"' if self.style == "wechat" and name in WECHAT else ""
        return f"<{name}{attrs}{st}>" if void else f"<{name}{attrs}{st}>{inner}</{name}>"

    # ---- 行内 ----
    def inline(self, s: str) -> str:
        codes: list[str] = []

        def keep_code(m):
            codes.append(self.tag("code", html.escape(m[1])))
            return f"\x00{len(codes) - 1}\x00"

        s = re.sub(r"`([^`]+)`", keep_code, s)
        s = html.escape(s, quote=False)
        s = re.sub(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", lambda m: self.tag("img", attrs=f' src="{html.escape(m[1])}" alt=""', void=True), s)
        s = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", s)
        s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
        s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", lambda m: self.tag("img", attrs=f' src="{m[2]}" alt="{m[1]}"', void=True), s)
        s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", self.link, s)
        s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: self.tag("strong", m[1] or m[2]), s)
        s = re.sub(r"(?<![*A-Za-z0-9])\*(?!\s)(.+?)(?<!\s)\*(?![*A-Za-z0-9])", lambda m: self.tag("em", m[1]), s)
        return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m[1])], s)

    def link(self, m) -> str:
        text, url = m[1], html.unescape(m[2])
        if self.style == "wechat" and "mp.weixin.qq.com" not in url:  # 公众号正文里外链点不开，改成文末注释
            if url not in self.links:
                self.links.append(url)
            return f"{text}{self.tag('sup', f'[{self.links.index(url) + 1}]')}"
        return self.tag("a", text, f' href="{html.escape(url)}"')

    # ---- 块 ----
    def render(self, md: str) -> str:
        md = re.sub(r"^---\n.*?\n---\n", "", md.replace("\r\n", "\n"), count=1, flags=re.S)
        md = re.sub(r"[ \t]*〔来自[^〕]*〕", "", md)      # 草稿里注明出处的标记，排版时去掉
        md = re.sub(r"%%.*?%%", "", md, flags=re.S)     # Obsidian 注释
        lines = md.split("\n")
        out: list[str] = []
        i = 0
        while i < len(lines):
            ln = lines[i]
            if not ln.strip():
                i += 1
                continue
            if ln.lstrip().startswith("```"):
                j = i + 1
                while j < len(lines) and not lines[j].lstrip().startswith("```"):
                    j += 1
                out.append(self.tag("pre", html.escape("\n".join(lines[i + 1:j]))))
                i = j + 1
                continue
            m = re.match(r"^(#{1,6})\s+(.*)", ln)
            if m:
                level = min(len(m[1]), 4)
                out.append(self.tag(f"h{level}", self.inline(m[2].strip())))
                i += 1
                continue
            if re.match(r"^\s*([-*_])\s*(\1\s*){2,}$", ln):
                out.append(self.tag("hr", void=True))
                i += 1
                continue
            if ln.startswith(">"):
                j = i
                buf = []
                while j < len(lines) and lines[j].startswith(">"):
                    buf.append(re.sub(r"^>\s?", "", lines[j]))
                    j += 1
                buf = [b for b in buf if not re.match(r"^\[!\w+\][-+]?\s*$", b)]
                buf = [re.sub(r"^\[!\w+\][-+]?\s*", "", b) for b in buf]
                out.append(self.tag("blockquote", self.render("\n".join(buf))))
                i = j
                continue
            if "|" in ln and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
                j = i + 2
                rows = []
                while j < len(lines) and "|" in lines[j] and lines[j].strip():
                    rows.append(self.cells(lines[j]))
                    j += 1
                head = "".join(self.tag("th", self.inline(c)) for c in self.cells(ln))
                body = "".join(self.tag("tr", "".join(self.tag("td", self.inline(c)) for c in r)) for r in rows)
                out.append(self.tag("table", self.tag("tr", head) + body))
                i = j
                continue
            if re.match(r"^\s*([-*+]|\d+[.)])\s+", ln):
                j = i
                while j < len(lines) and (re.match(r"^\s*([-*+]|\d+[.)])\s+", lines[j]) or
                                          (lines[j].startswith("  ") and lines[j].strip())):
                    j += 1
                out.append(self.list_block(lines[i:j]))
                i = j
                continue
            j = i
            buf = []
            while j < len(lines) and lines[j].strip() and not re.match(r"^(#{1,6}\s|>|```|\s*([-*+]|\d+[.)])\s+)", lines[j]):
                buf.append(lines[j].strip())
                j += 1
            out.append(self.tag("p", "<br>".join(self.inline(b) for b in buf)))
            i = max(j, i + 1)
        return "\n".join(out)

    @staticmethod
    def cells(ln: str) -> list[str]:
        s = ln.strip().strip("|")
        return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]

    def list_block(self, lines: list[str]) -> str:
        items: list[tuple[int, bool, str]] = []
        for ln in lines:
            m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)", ln)
            if m:
                items.append((len(m[1].replace("\t", "    ")), m[2][0].isdigit(), re.sub(r"^\[[ xX]\]\s*", "", m[3])))
            elif items:
                ind, ordered, text = items[-1]
                items[-1] = (ind, ordered, text + " " + ln.strip())
        out, k = "", 0
        while k < len(items):
            part, k = self.nest(items, k)
            out += part
        return out

    def nest(self, items, k) -> tuple[str, int]:
        base, ordered = items[k][0], items[k][1]
        parts = []
        while k < len(items) and items[k][0] >= base:
            ind, kind, text = items[k]
            if ind == base and kind != ordered:  # 同一层换了有序/无序，另起一个列表
                break
            if ind > base:
                sub, k = self.nest(items, k)
                if parts:
                    parts[-1] = parts[-1][: -len("</li>")] + sub + "</li>"
                continue
            parts.append(self.tag("li", self.inline(text)))
            k += 1
        return self.tag("ol" if ordered else "ul", "".join(parts)), k


def to_html(md: str, style: str, title: str = "") -> str:
    r = Renderer(style)
    body = r.render(md)
    if style == "wechat":
        if r.links:
            refs = "".join(r.tag("li", html.escape(u)) for u in r.links)
            body += "\n" + r.tag("hr", void=True) + r.tag("p", r.tag("strong", "参考链接")) + r.tag("ol", refs)
        return f'<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(title)}</title></head>\n' \
               f'<body><section style="{WECHAT["body"]}">\n{body}\n</section></body></html>\n'
    css = RESUME_CSS if style == "resume" else PLAIN_CSS
    return f'<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(title)}</title>' \
           f'<style>{css}</style></head>\n<body>\n{body}\n</body></html>\n'


def find_browser() -> str | None:
    cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
             "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
             "/Applications/Chromium.app/Contents/MacOS/Chromium",
             r"C:\Program Files\Google\Chrome\Application\chrome.exe",
             r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
             r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
    for c in cands:
        if Path(c).exists():
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def to_pdf(html_file: Path, pdf: Path) -> bool:
    browser = find_browser()
    if not browser:
        print("没找到 Chrome 或 Edge：用浏览器打开 HTML，按 Ctrl/Cmd+P 选「另存为 PDF」，边距选「无」")
        return False
    pdf.parent.mkdir(parents=True, exist_ok=True)
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--print-to-pdf-no-header",
           f"--print-to-pdf={pdf}", html_file.resolve().as_uri()]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"打 PDF 失败：{e}")
        return False
    return pdf.exists() and pdf.stat().st_size > 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Markdown 排版成 HTML / PDF")
    ap.add_argument("file")
    ap.add_argument("--style", choices=["wechat", "resume", "plain"], default="plain")
    ap.add_argument("--out")
    ap.add_argument("--pdf", action="store_true")
    ap.add_argument("--pdf-out")
    a = ap.parse_args(argv)
    src = Path(a.file)
    md = src.read_text(encoding="utf-8")
    title = (re.search(r"^#\s+(.+)$", md, re.M) or [None, src.stem])[1].strip()
    out = Path(a.out) if a.out else vault_root() / "_系统" / "缓存" / "排版" / f"{src.stem}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(to_html(md, a.style, title), encoding="utf-8")
    print(f"HTML：{out}")
    if a.pdf or a.pdf_out:
        pdf = Path(a.pdf_out) if a.pdf_out else src.with_suffix(".pdf")
        if to_pdf(out, pdf):
            print(f"PDF：{pdf}")
        else:
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
