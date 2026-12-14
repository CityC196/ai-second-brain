# /// script
# requires-python = ">=3.11"
# ///
"""撤销某一次每日整理：用快照找出那次改了哪些文字文件，按文件退回。只用标准库，靠 _系统/工具/快照.py。

用法（在库根目录运行；先 plan 给用户看，用户同意了再 apply）：
  undo.py list                    最近几次每日整理（编号 1 是最近一次）
  undo.py plan [--run N]          第 N 次改了什么、准备怎么退（不动文件）
  undo.py apply [--run N] [--force]
      先打一次「撤销前」快照，再：改过的退回整理前的版本；删掉的、挪走的恢复；
      新建的挪进 _系统/待审/打算删的/撤销 <日期>/，并在待审清单「打算删的」记一行。
      整理之后又被改过的文件默认跳过（--force 才覆盖；覆盖前的版本仍在「撤销前」快照里）。
  另可 --base <提交> --head <提交> 直接指定范围。
不退：_系统/日志.md（留着当记录）。快照只管文字文件：PDF、图片、录音的挪动要照 plan 里列的日志行手动挪回。
"""
from __future__ import annotations

import argparse
import datetime as dt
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

KEEP = {"_系统/日志.md"}
INSIDE_RUN = ("任务前：",)


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def snapshot_script(vault: Path) -> Path:
    p = vault / "_系统" / "工具" / "快照.py"
    return p if p.exists() else Path(__file__).resolve().parents[3] / "工具" / "快照.py"


def snap(vault: Path, *args: str) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(snapshot_script(vault)), *args], cwd=vault, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env={**os.environ, "VAULT": str(vault), "PYTHONIOENCODING": "utf-8"})
    return p.returncode, p.stdout + p.stderr


def git(vault: Path, *args: str) -> str:
    code, out = snap(vault, "git", "-c", "core.quotepath=false", *args)
    if code != 0:
        raise SystemExit(f"快照的 git 出错：{out.strip()[:300]}")
    return out


def commits(vault: Path, n: int = 300) -> list[tuple[str, str, str]]:
    """[(提交号, 时间, 说明)]，新的在前。"""
    code, out = snap(vault, "git", "log", f"-{n}", "--format=%H%x09%ci%x09%s")
    if code != 0:  # 还没打过快照
        return []
    return [tuple(ln.split("\t", 2)) for ln in out.splitlines() if ln.count("\t") >= 2]


def runs(vault: Path) -> list[dict]:
    """每次每日整理的 (起点, 终点)。起点 = 「每日整理后」往前第一个不是「任务前：」的提交。"""
    cs = commits(vault)
    out = []
    for i, (h, when, msg) in enumerate(cs):
        if not msg.startswith("每日整理后"):
            continue
        j = i + 1
        while j < len(cs) and cs[j][2].startswith(INSIDE_RUN):
            j += 1
        if j < len(cs):
            out.append({"head": h, "base": cs[j][0], "时间": when[:16], "起点时间": cs[j][1][:16], "起点说明": cs[j][2]})
    return out


def plan(vault: Path, base: str, head: str) -> dict:
    changes = []
    for ln in git(vault, "diff", "--name-status", "-M", base, head).splitlines():
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        st = parts[0][0]
        if st == "R" and len(parts) >= 3:
            changes.append({"状态": "R", "旧": parts[1], "新": parts[2]})
        elif st in "MAD":
            changes.append({"状态": st, "旧": parts[1], "新": parts[1]})
    changes = [c for c in changes if c["旧"] not in KEEP and c["新"] not in KEEP]
    later = set(git(vault, "diff", "--name-only", head).splitlines())
    for c in changes:
        c["之后又改过"] = bool({c["旧"], c["新"]} & later)
    return {"base": base, "head": head, "改动": changes, "挪动记录": moves_in_log(vault, base, head)}


def moves_in_log(vault: Path, base: str, head: str) -> list[str]:
    """日志里这次整理期间的「→」行：快照管不到的非文字文件挪动，要手动挪回。"""
    log = vault / "_系统" / "日志.md"
    if not log.exists():
        return []
    t0 = git(vault, "log", "-1", "--format=%ci", base).strip()[:16]
    t1 = git(vault, "log", "-1", "--format=%ci", head).strip()[:16]
    out = []
    for ln in log.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", ln)
        if m and t0 <= m[1] <= t1 and "→" in ln:
            out.append(ln[2:])
    return out


def show(p: dict) -> str:
    names = {"M": "退回整理前的版本", "D": "恢复被删的", "R": "挪回原处", "A": "新建的，挪进 打算删的/"}
    lines = []
    for st in "MDRA":
        group = [c for c in p["改动"] if c["状态"] == st and not c["之后又改过"]]
        if group:
            lines.append(f"{names[st]}（{len(group)} 个）：")
            lines += [f"  {c['新']} → {c['旧']}" if st == "R" else f"  {c['新']}" for c in group]
    skip = [c for c in p["改动"] if c["之后又改过"]]
    if skip:
        lines.append(f"整理之后又改过，默认跳过（{len(skip)} 个，加 --force 才覆盖）：")
        lines += [f"  {c['新']}" for c in skip]
    if p["挪动记录"]:
        lines.append("快照管不到的挪动（PDF、图片、录音等），要退就照这些日志手动挪回：")
        lines += [f"  {x}" for x in p["挪动记录"]]
    return "\n".join(lines) or "这次整理没改文字文件"


def queue_line(vault: Path, folder: str, files: list[str], day: str) -> None:
    q = vault / "_系统" / "待审" / "待审清单.md"
    text = q.read_text(encoding="utf-8") if q.exists() else "# 待审清单\n\n## 打算删的\n"
    entry = [f"- [ ] 撤销每日整理时挪出来的 {len(files)} 个新文件（{folder}）",
             "  - 是什么：那次整理新建的笔记或文件；你说了撤销那次整理，所以先挪开",
             "  - 原来在哪：" + "、".join(files[:8]) + ("……" if len(files) > 8 else ""),
             f"  - 哪天：{day}"]
    lines = text.rstrip("\n").split("\n")
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == "## 打算删的")
    except StopIteration:
        lines += ["", "## 打算删的"]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = lines[start + 1:end]
    while body and not body[-1].strip():
        body.pop()
    lines[start + 1:end] = (body or [""]) + entry + ([""] if end < len(lines) else [])
    q.parent.mkdir(parents=True, exist_ok=True)
    q.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def apply(vault: Path, p: dict, force: bool, today: dt.date) -> dict:
    code, out = snap(vault, "撤销前")
    if code != 0:
        raise SystemExit(f"打「撤销前」快照失败，没动任何文件：{out.strip()[:200]}")
    stamp = dt.datetime.now().strftime("%H%M%S")
    folder = f"_系统/待审/打算删的/撤销 {today.isoformat()} {stamp}"
    done = {"退回": 0, "挪开": [], "跳过": 0}
    for c in p["改动"]:
        if c["之后又改过"] and not force:
            done["跳过"] += 1
            continue
        if c["状态"] in "MD":
            git(vault, "checkout", p["base"], "--", c["旧"])
            done["退回"] += 1
        elif c["状态"] == "R":
            new, old = vault / c["新"], vault / c["旧"]
            if new.exists() and not old.exists():
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(new), str(old))
            git(vault, "checkout", p["base"], "--", c["旧"])
            done["退回"] += 1
        elif c["状态"] == "A":
            src = vault / c["新"]
            if src.exists():
                dest = vault / folder / c["新"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))
                done["挪开"].append(c["新"])
    if done["挪开"]:
        queue_line(vault, folder, done["挪开"], today.isoformat())
    log = vault / "_系统" / "日志.md"
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"- {dt.datetime.now():%Y-%m-%d %H:%M} 撤销每日整理（{p['head'][:8]}）：退回 {done['退回']} 个，"
                f"新文件挪进 {folder}/ {len(done['挪开'])} 个，跳过 {done['跳过']} 个\n")
    snap(vault, "撤销每日整理后")
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="撤销一次每日整理")
    ap.add_argument("cmd", choices=["list", "plan", "apply"])
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--base")
    ap.add_argument("--head")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    vault = vault_root()
    rs = runs(vault)
    if a.cmd == "list":
        if not rs:
            print("快照里没找到每日整理的记录（没有「每日整理后」的提交）")
        for i, r in enumerate(rs[:10], 1):
            print(f"{i}. {r['时间']} 结束的那次（起点：{r['起点时间']} {r['起点说明']}）")
        return 0
    if a.base and a.head:
        base, head = a.base, a.head
    else:
        if not 1 <= a.run <= len(rs):
            raise SystemExit(f"没有第 {a.run} 次，先跑 list 看看")
        base, head = rs[a.run - 1]["base"], rs[a.run - 1]["head"]
    p = plan(vault, base, head)
    print(show(p))
    if a.cmd == "apply":
        d = apply(vault, p, a.force, dt.date.today())
        print(f"\n撤销好了：退回 {d['退回']} 个，新文件挪开 {len(d['挪开'])} 个，跳过 {d['跳过']} 个。"
              "反悔的话，「撤销前」快照里有撤销之前的样子。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
