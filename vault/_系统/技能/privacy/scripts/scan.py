# /// script
# requires-python = ">=3.11"
# ///
"""扫库里的敏感信息：身份证号（校验位）、手机号、银行卡号（Luhn 校验）、邮箱、住址。只用标准库。

报告每处在哪个文件第几行，值一律打码，报告本身可以放心给 AI 看。只读，不改任何文件。

用法（在库根目录运行）：
  scan.py                     扫整个库（跳过 _系统/缓存、.obsidian、.git、.trash 和「AI 不读」的文件夹）
  scan.py 个人资料 每周        只扫这几个文件夹或文件
  scan.py --summary           只出各类的数量和最多的几个文件（周报体检用）
  scan.py --only 身份证,手机号 / --skip 邮箱
  scan.py --json              机器读的格式
  scan.py --include-ai-ignore 连「AI 不读」的文件夹也扫
「AI 不读」的文件夹写在 我的规则.md 的「## AI 不读」一节，一行一个（见 ai_ignore.py）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

TEXT_EXT = {".md", ".txt", ".csv", ".json", ".jsonl", ".canvas", ".html", ".htm", ".yml", ".yaml", ".toml", ".srt", ".vtt"}
SKIP = ["_系统/缓存", ".obsidian", ".git", ".trash", "node_modules", "_系统/技能"]
MAX_SIZE = 5 * 1024 * 1024
TYPES = ["身份证", "手机号", "银行卡", "邮箱", "住址"]


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def ai_ignore_list(vault: Path) -> list[str]:
    """我的规则.md 里「## AI 不读」一节下面 `- 文件夹/` 的行。"""
    p = vault / "我的规则.md"
    if not p.exists():
        return []
    out, inside = [], False
    for ln in p.read_text(encoding="utf-8").split("\n"):
        if ln.startswith("## "):
            inside = ln[3:].strip() == "AI 不读"
            continue
        m = re.match(r"^\s*-\s*`?([^`（(#]+?)`?\s*(?:[（(#].*)?$", ln) if inside else None
        if m and m[1].strip():
            out.append(m[1].strip().strip("/"))
    return out


# ---------- 校验 ----------

ID_W = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
ID_C = "10X98765432"


def id_ok(s: str) -> bool:
    s = s.upper()
    if not re.fullmatch(r"\d{17}[\dX]", s):
        return False
    try:
        import datetime as dt
        dt.date(int(s[6:10]), int(s[10:12]), int(s[12:14]))
    except ValueError:
        return False
    return ID_C[sum(int(a) * w for a, w in zip(s[:17], ID_W)) % 11] == s[17]


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


# ---------- 匹配 ----------

RE_ID = re.compile(r"(?<![0-9A-Za-z])[1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])")
RE_PHONE = re.compile(r"(?<![\d+])(?:(?:\+|00)?86[- ]?)?(1[3-9]\d)[- ]?(\d{4})[- ]?(\d{4})(?!\d)")
RE_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){15,18}\d(?![\d-])")
RE_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w-])")
ZH = r"[一-龥]"
RE_ADDR = [
    re.compile(ZH + r"{1,12}(?:路|街|大道|大街|巷|弄|胡同|里)\s*\d+\s*(?:号|弄)(?:\s*" + ZH + r"{0,8})?(?:\s*\d+\s*(?:栋|幢|号楼|座))?(?:\s*\d+\s*单元)?(?:\s*\d+\s*室)?"),
    re.compile(r"\d+\s*(?:栋|幢|号楼|座)\s*(?:\d+\s*单元\s*)?\d+\s*(?:室|号|户)"),
    re.compile(r"(?:家庭住址|现住址|户籍地址|收货地址|通讯地址|住址|家住)\s*[:：]?\s*" + ZH + r"[^\n，。；]{3,40}"),
]


def mask(kind: str, v: str) -> str:
    d = re.sub(r"\D", "", v)
    if kind == "身份证":
        return v[:6] + "********" + v[-4:]
    if kind == "手机号":
        return d[-11:-8] + "****" + d[-4:]
    if kind == "银行卡":
        return d[:4] + " **** **** " + d[-4:]
    if kind == "邮箱":
        user, _, dom = v.partition("@")
        return (user[:1] + "***@" + dom) if user else v
    return v[:6] + "…"


def scan_line(line: str, only: set[str]) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    if "身份证" in only:
        for m in RE_ID.finditer(line):
            if id_ok(m[0]):
                hits.append(("身份证", mask("身份证", m[0])))
                taken.append(m.span())
    if "银行卡" in only:
        for m in RE_CARD.finditer(line):
            d = re.sub(r"\D", "", m[0])
            if 16 <= len(d) <= 19 and free(*m.span()) and luhn_ok(d) and not id_ok(d):
                hits.append(("银行卡", mask("银行卡", m[0])))
                taken.append(m.span())
    if "手机号" in only:
        for m in RE_PHONE.finditer(line):
            if free(*m.span()):
                hits.append(("手机号", mask("手机号", m[0])))
                taken.append(m.span())
    if "邮箱" in only:
        for m in RE_EMAIL.finditer(line):
            hits.append(("邮箱", mask("邮箱", m[0])))
    if "住址" in only:
        seen = False
        for rx in RE_ADDR:
            m = rx.search(line)
            if m and not seen:
                hits.append(("住址", mask("住址", m[0].strip())))
                seen = True
    return hits


def files(vault: Path, targets: list[str], skip: list[str]) -> list[Path]:
    roots = [vault / t for t in targets] if targets else [vault]
    out = []
    for r in roots:
        cand = [r] if r.is_file() else (p for p in r.rglob("*") if p.is_file())
        for p in cand:
            rel = p.relative_to(vault).as_posix() if p.is_relative_to(vault) else p.as_posix()
            if any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in skip):
                continue
            if p.suffix.lower() in TEXT_EXT and p.stat().st_size <= MAX_SIZE:
                out.append(p)
    return sorted(set(out))


def scan(vault: Path, targets: list[str] | None = None, only: set[str] | None = None, include_ignored: bool = False) -> list[dict]:
    skip = SKIP + ([] if include_ignored else ai_ignore_list(vault))
    only = only or set(TYPES)
    result = []
    for p in files(vault, targets or [], skip):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for no, line in enumerate(text.split("\n"), 1):
            for kind, val in scan_line(line, only):
                result.append({"文件": p.relative_to(vault).as_posix() if p.is_relative_to(vault) else p.as_posix(),
                               "行": no, "类型": kind, "值": val})
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="扫敏感信息")
    ap.add_argument("targets", nargs="*")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--skip")
    ap.add_argument("--include-ai-ignore", action="store_true")
    a = ap.parse_args(argv)
    vault = vault_root()
    only = set(TYPES)
    if a.only:
        only = {x.strip() for x in a.only.replace("，", ",").split(",")} & set(TYPES)
    if a.skip:
        only -= {x.strip() for x in a.skip.replace("，", ",").split(",")}
    hits = scan(vault, a.targets, only, a.include_ai_ignore)
    if a.json:
        print(json.dumps(hits, ensure_ascii=False, indent=1))
        return 0
    if not hits:
        print("没扫到敏感信息")
        return 0
    by_type = Counter(h["类型"] for h in hits)
    by_file = Counter(h["文件"] for h in hits)
    if not a.summary:
        for h in hits:
            print(f"{h['文件']}:{h['行']}  {h['类型']}  {h['值']}")
        print()
    print("共 " + str(len(hits)) + " 处：" + "，".join(f"{k} {by_type[k]}" for k in TYPES if by_type[k]) + f"；涉及 {len(by_file)} 个文件")
    print("最多的文件：" + "；".join(f"{f}（{n}）" for f, n in by_file.most_common(5)))
    ignored = ai_ignore_list(vault)
    if ignored and not a.include_ai_ignore:
        print("没扫「AI 不读」的：" + "、".join(ignored))
    return 0


if __name__ == "__main__":
    sys.exit(main())
