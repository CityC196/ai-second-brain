# /// script
# requires-python = ">=3.11"
# ///
"""晨间简报：只读库里的数据，写一页 每周/<本周>/YYYY-MM-DD 晨报.md。只用标准库，不用 AI 也能跑。

内容：到期和过期的待办、今天要复习的、到期要回看的决定、昨天晨报里没勾掉的、审批台还剩几条、昨晚整理跑成没有。
重跑会覆盖，但你已经勾掉的行和「我今天还要做」一节会保留。

用法（在库根目录运行）：
  brief.py                    写今天的晨报
  brief.py --print            只打印，不写文件
  brief.py --date YYYY-MM-DD  指定日期
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

SKILLS = Path(__file__).resolve().parents[2]
USER_SECTION = "## 我今天还要做"
QUEUE_SECTIONS = ["话题候选", "待办候选", "做法候选", "观点候选", "知识候选", "要问你的", "打算删的"]


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def week_dir(vault: Path, day: dt.date) -> Path:
    mon = day - dt.timedelta(days=day.weekday())
    return vault / "每周" / f"{mon:%Y-%m-%d}_{mon + dt.timedelta(days=6):%m-%d}"


def brief_path(vault: Path, day: dt.date) -> Path:
    return week_dir(vault, day) / f"{day.isoformat()} 晨报.md"


def load_skill(rel: str):
    """借用别的技能的脚本（复习、决策）；没装就返回 None。"""
    p = SKILLS / rel
    if not p.exists():
        return None
    sys.dont_write_bytecode = True  # 不在库里留 __pycache__
    spec = importlib.util.spec_from_file_location(p.stem + "_mod", p)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        return None
    return mod


def sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    cur = None
    for ln in text.split("\n"):
        if ln.startswith("## "):
            cur = ln[3:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(ln)
    return out


def todos(vault: Path, today: dt.date) -> tuple[list[str], list[str], dict[str, int]]:
    """返回 (到期或过期的, 标了紧急的, 各类还开着几件)。"""
    p = vault / "每周" / "待办清单.md"
    if not p.exists():
        return [], [], {}
    due, urgent, counts = [], [], {}
    for name, lines in sections(p.read_text(encoding="utf-8")).items():
        if "做完" in name:
            continue
        open_items = [ln for ln in lines if re.match(r"^- \[ \]", ln)]
        if open_items:
            counts[name] = len(open_items)
        for ln in open_items:
            item = ln[6:].strip()
            dates = []
            for m in re.finditer(r"\d{4}-\d{2}-\d{2}", item):
                try:
                    dates.append(dt.date.fromisoformat(m[0]))
                except ValueError:
                    pass
            if dates and min(dates) <= today:
                d = min(dates)
                tag = "今天到期" if d == today else f"过期 {(today - d).days} 天"
                due.append(f"{item}（{tag}）")
            elif "【紧急】" in item:
                urgent.append(item)
    return due, urgent, counts


def queue_counts(vault: Path) -> dict[str, int]:
    p = vault / "_系统" / "待审" / "待审清单.md"
    if not p.exists():
        return {}
    secs = sections(p.read_text(encoding="utf-8"))
    return {k: sum(1 for ln in secs.get(k, []) if re.match(r"^- \[ \]", ln)) for k in QUEUE_SECTIONS if k in secs}


def last_run(vault: Path) -> str:
    p = vault / "_系统" / "日志.md"
    if not p.exists():
        return ""
    lines = [ln for ln in p.read_text(encoding="utf-8").split("\n") if ln.startswith("- ")]
    idx = max((i for i, ln in enumerate(lines) if "【每日整理】" in ln), default=None)
    if idx is None:
        return "还没有每日整理的记录"
    when = (re.match(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", lines[idx]) or [None, "?"])[1]
    prev = max((i for i, ln in enumerate(lines[:idx]) if "【每日整理】" in ln), default=-1)
    failed = sum(1 for ln in lines[prev + 1:] if "【没跑成】" in ln)
    return f"最近一次每日整理在 {when}" + (f"，之后有 {failed} 处【没跑成】，看审批台最上面" if failed else "，没有出错")


def unfinished_yesterday(vault: Path, today: dt.date) -> list[str]:
    p = brief_path(vault, today - dt.timedelta(days=1))
    if not p.exists():
        return []
    secs = sections(p.read_text(encoding="utf-8"))
    out = []
    for name in ("到期的待办", "今天要复习的", USER_SECTION[3:]):
        for ln in secs.get(name, []):
            if re.match(r"^- \[ \]", ln) and ln[6:].strip():
                out.append(re.sub(r"（(今天到期|过期 \d+ 天)）$", "", ln[6:].strip()))
    return out


def build(vault: Path, today: dt.date) -> str:
    due, urgent, counts = todos(vault, today)
    review = load_skill("course-review/scripts/review.py")
    reviews = review.cmd_due(review.trackers([], vault), today) if review else []
    decide = load_skill("decide/scripts/due.py")
    decisions = decide.due(vault, today) if decide else []
    q = queue_counts(vault)
    weekday = "一二三四五六日"[today.weekday()]
    out = ["---", f"date: {today.isoformat()}", "类型: 晨报", "来源: brief.py 读库里的数据", "---",
           f"# {today.isoformat()} 周{weekday} 晨报", ""]
    out += ["## 到期的待办", ""]
    out += [f"- [ ] {x}" for x in due] or ["今天没有到期的。"]
    if urgent:
        out += ["", "标了【紧急】的：", ""] + [f"- [ ] {x}" for x in urgent]
    if counts:
        out += ["", "待办清单里还开着：" + "，".join(f"{k} {v} 件" for k, v in counts.items())]
    out += ["", "## 今天要复习的", ""]
    out += [f"- [ ] {r['课程']}｜{r['知识点']}（{r['掌握度']}" + (f"，过期 {r['过期天数']} 天" if r["过期天数"] else "") + "）"
            for r in reviews] or ["今天没有到期的复习。" if review else "（没装复习追踪）"]
    if decisions:
        out += ["", "## 该回看的决定", ""]
        out += [f"- [ ] {d['决定']}（{d['定下']} 定的）[[{d['页']}]]" for d in decisions]
    current = {re.sub(r"（(今天到期|过期 \d+ 天)）$", "", ln) for ln in due + urgent}
    left = [x for x in unfinished_yesterday(vault, today) if x not in current]
    if left:
        out += ["", "## 昨天没做完的", ""] + [f"- [ ] {x}" for x in left]
    total = sum(q.values())
    out += ["", "## 审批台", ""]
    out.append(f"还有 {total} 条没定：" + "，".join(f"{k} {v}" for k, v in q.items() if v) if total else "没有等你定的。")
    run = last_run(vault)
    if run:
        out.append(run + "。")
    out += ["", USER_SECTION, "", "- [ ] ", ""]
    return "\n".join(out)


def keep_user_state(new: str, old: str) -> str:
    """保留旧晨报里勾掉的行和「我今天还要做」一节。"""
    done = {ln[6:].strip() for ln in old.split("\n") if re.match(r"^- \[[xX]\]", ln)}
    lines = [("- [x] " + ln[6:]) if re.match(r"^- \[ \]", ln) and ln[6:].strip() in done else ln for ln in new.split("\n")]
    old_user = sections(old).get(USER_SECTION[3:])
    text = "\n".join(lines)
    if old_user is not None and any(x.strip() not in ("", "- [ ]") for x in old_user):
        head = text.split(USER_SECTION)[0]
        text = head + USER_SECTION + "\n" + "\n".join(old_user).rstrip("\n") + "\n"
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="晨间简报")
    ap.add_argument("--date")
    ap.add_argument("--print", action="store_true")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.date) if a.date else dt.date.today()
    vault = vault_root()
    text = build(vault, today)
    path = brief_path(vault, today)
    if path.exists():
        text = keep_user_state(text, path.read_text(encoding="utf-8"))
    if a.print:
        print(text)
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
    print(f"晨报写好了：{path.relative_to(vault).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
