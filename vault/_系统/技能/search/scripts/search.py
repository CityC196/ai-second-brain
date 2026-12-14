# /// script
# requires-python = ">=3.11"
# ///
"""在库里按关键词找笔记，按命中多少排序，给出文件和命中的行。只用标准库，Windows、macOS、Linux 一样用。

用法（在库根目录运行）：
  search.py 关键词1 关键词2 …           每个词都要出现（同一篇里，不必同一行）
  search.py 关键词1 关键词2 --any       出现任意一个就算
  search.py 词 --in 课程 --in 阅读      只在这几个文件夹里找
  search.py 词 --limit 30 --lines 5     最多列 30 篇，每篇最多 5 行
  search.py --name 关键词              只按文件名找
  search.py 词 --system                连 _系统/（规则、待审清单）和根目录的 AGENTS.md 等也搜
默认跳过：_系统/、根目录的规则文件、.obsidian、.git、.trash，以及 我的规则.md「## AI 不读」列的文件夹。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

EXT = {".md", ".txt", ".canvas", ".csv"}
SKIP = [".obsidian", ".git", ".trash", ".claude", ".agents", "node_modules", "_系统"]
SYSTEM_SKIP = [".obsidian", ".git", ".trash", ".claude", ".agents", "node_modules", "_系统/缓存", "_系统/数据", "_系统/技能",
               "_系统/工具", "_系统/审批台", "_系统/录音/音频"]
ROOT_RULES = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "我的规则.md", "README.md"}


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def ai_ignore_list(vault: Path) -> list[str]:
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


def walk(vault: Path, within: list[str], system: bool = False) -> list[Path]:
    skip = (SYSTEM_SKIP if system else SKIP) + ai_ignore_list(vault)
    roots = [vault / w for w in within] if within else [vault]
    out = []
    for r in roots:
        for dirpath, dirnames, filenames in os.walk(r):
            rel = Path(dirpath).relative_to(vault).as_posix()
            child = (lambda d: d if rel == "." else f"{rel}/{d}")
            dirnames[:] = [d for d in dirnames if not any(child(d) == s or child(d).startswith(s + "/") for s in skip)]
            for f in filenames:
                if rel == "." and f in ROOT_RULES and not system:
                    continue
                if Path(f).suffix.lower() in EXT:
                    out.append(Path(dirpath) / f)
    return out


def search(vault: Path, terms: list[str], any_term: bool = False, within: list[str] | None = None,
           name_only: bool = False, max_lines: int = 3, system: bool = False) -> list[dict]:
    terms = [t for t in terms if t.strip()]
    pats = [re.compile(re.escape(t), re.I) for t in terms]
    hits = []
    for p in walk(vault, within or [], system):
        rel = p.relative_to(vault).as_posix()
        in_name = [bool(rx.search(p.stem)) for rx in pats]
        if name_only:
            if (any if any_term else all)(in_name):
                hits.append({"文件": rel, "链接": f"[[{p.stem}]]", "分": sum(in_name) * 10, "行": []})
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = [bool(in_name[k] or rx.search(text)) for k, rx in enumerate(pats)]
        if not (any if any_term else all)(found):
            continue
        lines = []
        count = 0
        for no, ln in enumerate(text.split("\n"), 1):
            n = sum(len(rx.findall(ln)) for rx in pats)
            if n:
                count += n
                if len(lines) < max_lines:
                    lines.append((no, snippet(ln, pats)))
        score = sum(found) * 100 + sum(in_name) * 30 + min(count, 50)
        hits.append({"文件": rel, "链接": f"[[{p.stem}]]", "分": score, "行": lines})
    return sorted(hits, key=lambda h: (-h["分"], h["文件"]))


def snippet(line: str, pats: list[re.Pattern], width: int = 120) -> str:
    line = line.strip()
    if len(line) <= width:
        return line
    m = next((rx.search(line) for rx in pats if rx.search(line)), None)
    start = max(0, (m.start() if m else 0) - width // 3)
    return ("…" if start else "") + line[start:start + width] + ("…" if start + width < len(line) else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="库内关键词搜索")
    ap.add_argument("terms", nargs="*")
    ap.add_argument("--any", action="store_true")
    ap.add_argument("--in", dest="within", action="append", default=[])
    ap.add_argument("--name", action="store_true")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--lines", type=int, default=3)
    ap.add_argument("--system", action="store_true")
    a = ap.parse_args(argv)
    if not a.terms:
        ap.error("给至少一个关键词")
    vault = vault_root()
    hits = search(vault, a.terms, a.any, a.within, a.name, a.lines, a.system)
    if not hits:
        print("没找到。换个说法、少几个词，或者加 --any 再试")
        return 1
    for h in hits[: a.limit]:
        print(f"{h['链接']}  {h['文件']}")
        for no, s in h["行"]:
            print(f"    {no}: {s}")
    if len(hits) > a.limit:
        print(f"……还有 {len(hits) - a.limit} 篇，加 --limit 看更多")
    return 0


if __name__ == "__main__":
    sys.exit(main())
