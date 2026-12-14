# /// script
# requires-python = ">=3.11"
# ///
"""列出到了回看日期的决定；可以顺手写进待审清单「要问你的」。只用标准库。

决策页在 我的思考/决策/，frontmatter 里有 `下次回看: YYYY-MM-DD` 和 `状态:`（待回看 / 已结束）。

用法（在库根目录运行）：
  due.py                      列出今天到期和过期的
  due.py --days 7             未来 7 天内到期的也列
  due.py --to-queue           到期的写进 _系统/待审/待审清单.md「要问你的」（已经在里面的不重复写）
  due.py --date YYYY-MM-DD    指定今天
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

FOLDER = "我的思考/决策"
QUEUE = "_系统/待审/待审清单.md"


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def frontmatter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    out = {}
    for ln in (m[1].split("\n") if m else []):
        k, sep, v = ln.partition(":")
        if sep and k.strip() and not k.startswith(" "):
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def due(vault: Path, today: dt.date, days: int = 1) -> list[dict]:
    limit = today + dt.timedelta(days=max(days, 1) - 1)
    out = []
    for p in sorted((vault / FOLDER).glob("*.md")):
        fm = frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        if fm.get("类型") != "决策" or fm.get("状态") == "已结束":
            continue
        try:
            d = dt.date.fromisoformat(fm.get("下次回看", "")[:10])
        except ValueError:
            continue
        if d <= limit:
            out.append({"页": p.stem, "决定": fm.get("决定") or p.stem, "定下": fm.get("定下", ""), "信心": fm.get("信心", ""),
                        "下次回看": d.isoformat(), "过期天数": max(0, (today - d).days)})
    return out


def queue_append(vault: Path, section: str, entry: list[str], marker: str) -> bool:
    """在待审清单的某一节末尾追加一条；清单里已经有 marker 就不写。返回写了没有。"""
    p = vault / QUEUE
    text = p.read_text(encoding="utf-8") if p.exists() else f"# 待审清单\n\n## {section}\n"
    if marker in text:
        return False
    lines = text.rstrip("\n").split("\n")
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == f"## {section}")
    except StopIteration:
        lines += ["", f"## {section}"]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = lines[start + 1:end]
    while body and not body[-1].strip():
        body.pop()
    if not body:
        body = [""]
    new = lines[:start + 1] + body + entry + ([""] if end < len(lines) else []) + lines[end:]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(new).rstrip("\n") + "\n", encoding="utf-8")
    return True


def to_queue(vault: Path, items: list[dict], today: dt.date) -> int:
    n = 0
    for it in items:
        conf = f"，当时信心 {it['信心']}" if it["信心"] else ""
        entry = [f"- [ ] 该回看这个决定了：{it['决定']}（{it['定下']} 定的{conf}）",
                 f"  - 决策页：[[{it['页']}]]（里面有当时的备选、预测和「什么会让我改主意」）",
                 "  - 请写：现在结果怎么样、和当时的预测差多少、要不要改主意；还想再看一次就写哪天",
                 f"  - 哪天：{today.isoformat()}"]
        n += queue_append(vault, "要问你的", entry, f"[[{it['页']}]]")
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="到期要回看的决定")
    ap.add_argument("--date")
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--to-queue", action="store_true")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.date) if a.date else dt.date.today()
    vault = vault_root()
    items = due(vault, today, a.days)
    if not items:
        print("没有到期要回看的决定")
        return 0
    for it in items:
        late = f"，过期 {it['过期天数']} 天" if it["过期天数"] else ""
        print(f"{it['决定']}｜回看 {it['下次回看']}{late}｜[[{it['页']}]]")
    if a.to_queue:
        print(f"写进待审清单「要问你的」{to_queue(vault, items, today)} 条（已经在里面的没重复写）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
