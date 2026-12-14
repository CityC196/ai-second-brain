# /// script
# requires-python = ">=3.11"
# ///
"""标出稿子里的 AI 腔：词表在 ../references/去AI腔.md（反引号里的词；re: 开头的是正则）。只用标准库，只读。

用法：check_tone.py <稿子.md>
输出每处的行号、命中的词和改法建议，最后按词统计。代码块和 frontmatter 不查。
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

WORDS = Path(__file__).resolve().parents[1] / "references" / "去AI腔.md"


def load_rules(path: Path = WORDS) -> list[tuple[str, re.Pattern, str]]:
    rules = []
    for ln in path.read_text(encoding="utf-8").split("\n"):
        m = re.match(r"^- `(.+?)`[:：]\s*(.*)$", ln)
        if not m:
            continue
        raw, tip = m[1], m[2].strip()
        if raw.startswith("re:"):
            try:
                rx = re.compile(raw[3:], re.M)
            except re.error:
                continue
            label = raw[3:]
        else:
            rx, label = re.compile(re.escape(raw)), raw
        rules.append((label, rx, tip))
    return rules


def check(text: str, rules: list[tuple[str, re.Pattern, str]]) -> list[tuple[int, str, str, str]]:
    text = re.sub(r"^---\n.*?\n---\n", lambda m: "\n" * m[0].count("\n"), text, count=1, flags=re.S)
    hits, in_code = [], False
    for no, ln in enumerate(text.split("\n"), 1):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        for label, rx, tip in rules:
            for m in rx.finditer(ln):
                hits.append((no, m[0], label, tip))
    return hits


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("用法：check_tone.py <稿子.md>")
        return 1
    hits = check(Path(args[0]).read_text(encoding="utf-8"), load_rules())
    if not hits:
        print("没查到词表里的 AI 腔")
        return 0
    for no, found, _, tip in hits:
        print(f"第 {no} 行：「{found}」→ {tip}")
    c = Counter(label for _, _, label, _ in hits)
    print(f"\n共 {len(hits)} 处；最多的：" + "，".join(f"{k} ×{v}" for k, v in c.most_common(5)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
