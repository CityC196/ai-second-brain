"""周报：系统计划任务每周日跑一次。步骤见 _系统/规则/周报.md。

用法：周报.py [这一周里的任意一天，默认今天]
"""
from __future__ import annotations

import datetime as dt
import sys

import 快照
from 公共 import CACHE, VAULT, log, now, py, week_dir
from 智能体 import run_task


def main() -> int:
    day = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.date.today()
    mon = day - dt.timedelta(days=day.weekday())
    sun = mon + dt.timedelta(days=6)
    CACHE.mkdir(parents=True, exist_ok=True)
    print(f"== {now()} 周报 {mon}–{sun}")
    快照.commit("周报前")
    from 每日整理 import submitted
    if submitted():
        code, mark = run_task("办审批台")
        if code != 0:
            log(f"周报前办审批台：{mark}", failed=True)
    conv = CACHE / f"对话-{mon}-{sun}.md"
    py("工具/对话记录.py", mon.isoformat(), sun.isoformat(), str(conv))
    check = CACHE / "库体检.txt"
    py("工具/库体检.py", out=check)
    target = week_dir(mon) / "周报.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    code, mark = run_task("周报", {"周一": mon.isoformat(), "周日": sun.isoformat(),
                                   "对话": conv.relative_to(VAULT).as_posix(), "体检": check.relative_to(VAULT).as_posix(),
                                   "周报": target.relative_to(VAULT).as_posix()})
    for s in ("待审导出.py", "待办导出.py"):
        py(f"工具/{s}")
    快照.commit("周报后")
    log(f"【周报】{mon}–{sun}：{mark}", failed=code != 0)
    print(mark)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
