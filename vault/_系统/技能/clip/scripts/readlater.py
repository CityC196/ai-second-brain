# /// script
# requires-python = ">=3.11"
# ///
"""稍后读队列：阅读/稍后读.md 里「## 待读」一行一个链接。只用标准库。

用法（在库根目录运行）：
  readlater.py list                       列出待处理的链接（已经有摘要的、失败 3 次的会标出来）
  readlater.py find <链接>                 阅读/ 里有没有这个链接的摘要
  readlater.py done <链接> --note "<摘要文件名，不带 .md>"   挪到「## 已处理」，记上摘要
  readlater.py fail <链接> --reason "原因"  留在待读，记一次失败
  readlater.py add <链接> [--comment "一句想法"]
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

QUEUE = "阅读/稍后读.md"
TEMPLATE = """# 稍后读

一行一个链接，后面可以跟一句你的想法。每日整理时会批量剪藏成 `阅读/` 里的摘要，处理完的挪到「已处理」。

## 待读

## 已处理
"""
URL_RE = re.compile(r"https?://[^\s<>\"'（）【】\[\]《》，。；、！？]+")


class _Url:
    """找一行里的第一个链接；末尾多出来的右括号（不配对的）不算链接的一部分。"""

    @staticmethod
    def search(line: str):
        m = URL_RE.search(line)
        if not m:
            return None
        text, end = m[0], m.end()
        while text.endswith(")") and text.count("(") < text.count(")"):
            text, end = text[:-1], end - 1
        return _Match(text, m.start(), end)


class _Match:
    def __init__(self, text: str, start: int, end: int):
        self.text, self._s, self._e = text, start, end

    def __getitem__(self, i: int) -> str:
        return self.text

    def start(self) -> int:
        return self._s

    def end(self) -> int:
        return self._e


URL = _Url()
TRACKING = re.compile(r"^(utm_\w+|spm\w*|from|scene|share\w*|chksm|isappinstalled|clicktime|enterid|sessionid|xtrack|vd_source|"
                      r"is_from_webapp|sender_device|xsec_\w+|app_platform|ivk_sa|bbid|ts|unique_k|mid_src|poc_token|wxfrom|key|ascene|devicetype|version|pass_ticket|lang|exportkey|acctmode|nettype|abtest_cookie|wx_header|fontScale)$", re.I)
MAX_FAIL = 3


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def normalize(url: str) -> str:
    """去掉分享、追踪参数和 #片段，便于判断是不是同一篇。公众号 /s?__biz=… 这种保留关键参数。"""
    u = urlsplit(url.strip().rstrip(".,，。;；"))
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not TRACKING.match(k)]
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    return urlunsplit(("https", host,
                       u.path.rstrip("/") or "/", urlencode(q), ""))


def sections(lines: list[str]) -> dict[str, tuple[int, int]]:
    heads = [(i, ln[3:].strip()) for i, ln in enumerate(lines) if ln.startswith("## ")]
    return {name: (i, heads[k + 1][0] if k + 1 < len(heads) else len(lines)) for k, (i, name) in enumerate(heads)}


def load(vault: Path) -> list[str]:
    p = vault / QUEUE
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(TEMPLATE, encoding="utf-8")
    return p.read_text(encoding="utf-8").split("\n")


def save(vault: Path, lines: list[str]) -> None:
    (vault / QUEUE).write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def summaries(vault: Path) -> dict[str, str]:
    """阅读/ 里 frontmatter 写了「链接:」的摘要：规范化链接 → 文件名。"""
    out = {}
    for p in (vault / "阅读").rglob("*.md") if (vault / "阅读").exists() else []:
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:1500]
        except OSError:
            continue
        m = re.search(r"^链接:\s*[\"']?(\S+?)[\"']?\s*$", head, re.M)
        if m and m[1].startswith("http"):
            out[normalize(m[1])] = p.stem
    return out


def pending(vault: Path) -> list[dict]:
    lines = load(vault)
    secs = sections(lines)
    if "待读" not in secs:
        return []
    a, b = secs["待读"]
    have = summaries(vault)
    out = []
    for i in range(a + 1, b):
        m = URL.search(lines[i])
        if not m:
            continue
        rest = (lines[i][:m.start()] + lines[i][m.end():]).strip()
        rest = re.sub(r"^[-*]\s*(\[ \]\s*)?", "", rest).strip()
        fails = len(re.findall(r"抓取失败", rest))
        comment = re.sub(r"（抓取失败[^）]*）", "", rest).strip()
        out.append({"行": i + 1, "链接": m[0], "随链接的文字": comment, "失败次数": fails,
                    "已有摘要": have.get(normalize(m[0]), "")})
    return out


def find_line(lines: list[str], url: str) -> int | None:
    secs = sections(lines)
    a, b = secs.get("待读", (0, len(lines)))
    key = normalize(url)
    for i in range(a + 1, b):
        m = URL.search(lines[i])
        if m and normalize(m[0]) == key:
            return i
    return None


def done(vault: Path, url: str, note: str, today: str) -> bool:
    lines = load(vault)
    i = find_line(lines, url)
    if i is None:
        return False
    line = lines.pop(i)
    m = URL.search(line)
    comment = re.sub(r"（抓取失败[^）]*）", "", (line[:m.start()] + line[m.end():])).strip()
    comment = re.sub(r"^[-*]\s*(\[ \]\s*)?", "", comment).strip()
    entry = f"- {today} {m[0]}" + (f" {comment}" if comment else "") + (f" → [[{note}]]" if note else "")
    secs = sections(lines)
    if "已处理" not in secs:
        lines += ["", "## 已处理", ""]
        secs = sections(lines)
    a, _ = secs["已处理"]
    if a + 1 >= len(lines) or lines[a + 1].strip():
        lines.insert(a + 1, "")
    lines.insert(a + 2, entry)  # 新处理的放最上面
    save(vault, lines)
    return True


def fail(vault: Path, url: str, reason: str, today: str) -> int:
    lines = load(vault)
    i = find_line(lines, url)
    if i is None:
        return -1
    lines[i] = lines[i].rstrip() + f"（抓取失败 {today}：{reason.strip()[:60]}）"
    save(vault, lines)
    return len(re.findall(r"抓取失败", lines[i]))


def add(vault: Path, url: str, comment: str) -> bool:
    lines = load(vault)
    if find_line(lines, url) is not None:
        return False
    secs = sections(lines)
    a, b = secs["待读"]
    k = b
    while k - 1 > a and not lines[k - 1].strip():
        k -= 1
    lines[k:k] = [f"- {url}" + (f" {comment}" if comment else "")] + ([""] if k == b else [])
    save(vault, lines)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="稍后读队列")
    ap.add_argument("cmd", choices=["list", "find", "done", "fail", "add"])
    ap.add_argument("url", nargs="?")
    ap.add_argument("--note", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--comment", default="")
    ap.add_argument("--date")
    a = ap.parse_args(argv)
    vault = vault_root()
    today = a.date or dt.date.today().isoformat()
    if a.cmd != "list" and not a.url:
        ap.error("要给链接")
    if a.cmd == "list":
        items = pending(vault)
        if not items:
            print("稍后读里没有待处理的链接")
        for it in items:
            flag = ""
            if it["已有摘要"]:
                flag = f"［已有摘要 [[{it['已有摘要']}]]，直接 done］"
            elif it["失败次数"] >= MAX_FAIL:
                flag = f"［失败 {it['失败次数']} 次，跳过，写进待审清单「要问你的」］"
            print(f"第 {it['行']} 行｜{it['链接']}｜{it['随链接的文字'] or '（没写想法）'}{flag}")
    elif a.cmd == "find":
        hit = summaries(vault).get(normalize(a.url))
        print(f"已有摘要：[[{hit}]]" if hit else "阅读/ 里还没有这个链接的摘要")
    elif a.cmd == "done":
        print("挪到「已处理」了" if done(vault, a.url, a.note, today) else "待读里没找到这个链接")
    elif a.cmd == "fail":
        n = fail(vault, a.url, a.reason or "没说原因", today)
        print("待读里没找到这个链接" if n < 0 else f"记了一次失败（共 {n} 次）")
    elif a.cmd == "add":
        print("加进待读了" if add(vault, a.url, a.comment) else "待读里已经有这个链接")
    return 0


if __name__ == "__main__":
    sys.exit(main())
