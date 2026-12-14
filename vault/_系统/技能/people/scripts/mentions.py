# /// script
# requires-python = ">=3.11"
# ///
"""数名字表里的每个人在多少篇不同的笔记里出现过，列出该建简卡的。只用标准库，只读。

用法（在库根目录运行）：
  mentions.py                 每人出现在几篇笔记里、有没有人物卡、该不该建
  mentions.py --name 张三     列出张三出现过的每一篇和那一行（建卡、补卡时当出处）
  mentions.py --min 3         几篇以上算「该建简卡」（默认 3）
名字表：人物/名字表.md 第一列是正确写法，第二列是录音里的错写法（用 、或 , 隔开，也算这个人）。
只数记录层和项目：每周/、课程/、阅读/、项目/、生活/。同一篇出现多次只算一次。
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

AREAS = ["每周", "课程", "阅读", "项目", "生活"]


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def name_table(vault: Path) -> list[dict]:
    p = vault / "人物" / "名字表.md"
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").split("\n"):
        if not ln.strip().startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if not cells or not cells[0] or cells[0] in ("正确写法",) or set(cells[0]) <= set("-: "):
            continue
        aliases = [x.strip() for x in re.split(r"[、,，/;；]", cells[1] if len(cells) > 1 else "") if x.strip()]
        out.append({"名字": cells[0], "别写法": aliases, "是谁": cells[2] if len(cells) > 2 else ""})
    return out


def notes(vault: Path) -> list[Path]:
    out = []
    for a in AREAS:
        if (vault / a).exists():
            out += [p for p in (vault / a).rglob("*.md") if p.name != "待办清单.md"]
    return sorted(out)


def count(vault: Path, people: list[dict], min_n: int = 3) -> list[dict]:
    texts = {p: p.read_text(encoding="utf-8", errors="replace") for p in notes(vault)}
    out = []
    for person in people:
        keys = [person["名字"]] + person["别写法"]
        hits = [p for p, t in texts.items() if any(k in t for k in keys)]
        hits.sort(key=lambda p: p.name, reverse=True)
        card = vault / "人物" / f"{person['名字']}.md"
        out.append({**person, "篇数": len(hits), "有卡": card.exists(), "该建卡": len(hits) >= min_n and not card.exists(),
                    "最近": [p.stem for p in hits[:5]]})
    return sorted(out, key=lambda x: -x["篇数"])


def lines_for(vault: Path, person: dict) -> list[tuple[str, int, str]]:
    keys = [person["名字"]] + person["别写法"]
    out = []
    for p in notes(vault):
        for no, ln in enumerate(p.read_text(encoding="utf-8", errors="replace").split("\n"), 1):
            if any(k in ln for k in keys):
                out.append((p.stem, no, ln.strip()[:150]))
    return sorted(out, key=lambda x: x[0], reverse=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="人物出现次数")
    ap.add_argument("--name")
    ap.add_argument("--min", type=int, default=3)
    a = ap.parse_args(argv)
    vault = vault_root()
    people = name_table(vault)
    if not people:
        print("名字表里还没有人")
        return 0
    if a.name:
        person = next((x for x in people if x["名字"] == a.name), {"名字": a.name, "别写法": [], "是谁": ""})
        rows = lines_for(vault, person)
        print(f"{a.name}：{len({r[0] for r in rows})} 篇，{len(rows)} 行")
        for stem, no, ln in rows:
            print(f"[[{stem}]] 第 {no} 行：{ln}")
        return 0
    for r in count(vault, people, a.min):
        tag = "有卡" if r["有卡"] else ("该建简卡" if r["该建卡"] else "")
        print(f"{r['名字']}｜{r['篇数']} 篇｜{tag or '—'}｜最近：" + "、".join(f"[[{s}]]" for s in r["最近"][:3]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
