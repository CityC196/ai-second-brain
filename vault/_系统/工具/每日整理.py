"""每日整理：系统计划任务每天跑一次；用户说「整理一下」时也可以当场跑。步骤见 _系统/规则/每日整理.md。

用法：
  每日整理.py              照常跑（写到昨天为止的随记）
  每日整理.py --含今天      也写今天到目前为止的随记（白天手动跑时用）
  每日整理.py --只 录音     只跑某几段：分拣 转写 录音 审批 随记 功能 导出 晨报（可写多个，用逗号隔开）
  每日整理.py --补跑        开机、登录时用：上次跑完已经是前天或更早才跑，否则什么都不做

某一段失败不影响后面的；失败记进 _系统/日志.md 的【没跑成】，第二天出现在审批台最上面。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import 快照
from 公共 import CACHE, FIXED_DIRS, FIXED_FILES, SYS, VAULT, config, log, now, py, today
from 智能体 import run_task

MEDIA = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma", ".webm", ".mp4", ".mov", ".mkv", ".m4v", ".3gp"}
TRANSCRIPT_HINTS = ("妙记", "听悟", "闪记", "转写", "文字稿", "transcript")
REC = SYS / "录音"
DONE_FILE = REC / "已整理.json"
MAX_FAIL = 3
MARK = "【每日整理】完成到 "


def loose_items(cfg: dict) -> list[Path]:
    fixed = set(FIXED_DIRS) | set(FIXED_FILES) | set(cfg["sort"].get("fixed") or [])
    return sorted(p for p in VAULT.iterdir() if not p.name.startswith(".") and p.name not in fixed)


def is_recording(p: Path) -> bool:
    if p.suffix.lower() in MEDIA | {".srt", ".vtt"}:
        return True
    return p.suffix.lower() in {".txt", ".docx"} and any(h in p.name.lower() for h in TRANSCRIPT_HINTS)


def stage_sort(cfg: dict) -> str:
    items = loose_items(cfg)
    inbox = VAULT / "录音收件箱"
    inbox.mkdir(exist_ok=True)
    moved = 0
    for p in items:
        if p.is_file() and is_recording(p):
            dest = inbox / p.name
            if dest.exists():
                dest = inbox / f"{p.stem}-{now().replace(':', '').replace(' ', '_')}{p.suffix}"
            shutil.move(str(p), dest)
            log(f"分拣：{p.name} → 录音收件箱/")
            moved += 1
    rest = [p for p in loose_items(cfg)]
    if not rest:
        return f"录音挪进收件箱 {moved} 个，没有别的要分拣"
    listing = "\n".join(f"- `{p.name}`{'（文件夹）' if p.is_dir() else ''}" for p in rest)
    code, mark = run_task("分拣", {"散落文件": listing}, deletable={p.name for p in rest})
    if code != 0:
        log(f"文件分拣：{mark}", failed=True)
    return f"录音挪进收件箱 {moved} 个；{mark}"


def stage_transcribe(cfg: dict) -> str:
    rec = cfg["recording"]
    notes = []
    if "plaud" in (rec.get("sources") or []):
        since = (today() - dt.timedelta(days=7)).isoformat()
        code, mark = run_task("拉取录音笔", {"从": since})
        notes.append(f"录音笔：{mark}")
        if code != 0:
            log(f"拉取录音笔：{mark}", failed=True)
    if rec.get("asr") == "none":
        return "；".join(notes + ["没开转写"])
    script = REC / "转写.py"
    if not script.exists():
        return "；".join(notes + ["还没装转写脚本"])
    out = CACHE / "转写输出.txt"
    CACHE.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    cmd = [uv, "run", str(script)] if uv else [sys.executable, str(script)]
    code = subprocess.run(cmd, cwd=VAULT, stdout=open(out, "w", encoding="utf-8"), stderr=subprocess.STDOUT,
                          env={**os.environ, "VAULT": str(VAULT), "PYTHONIOENCODING": "utf-8"}).returncode
    tail = [ln for ln in out.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()][-1:] or ["没有输出"]
    if code != 0:
        log(f"转写录音：{tail[0]}（输出见 _系统/缓存/转写输出.txt）", failed=True)
    return "；".join(notes + [f"转写：{tail[0]}"])


def load_done() -> dict:
    try:
        return json.loads(DONE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def stage_recordings(cfg: dict) -> str:
    done = load_done()
    folder = REC / "文字稿"
    todo = sorted(p for p in folder.glob("*.md") if done.get(p.name, {}).get("状态") != "done" and done.get(p.name, {}).get("失败", 0) < MAX_FAIL) if folder.exists() else []
    ok = 0
    for p in todo:
        code, mark = run_task("录音整理", {"文字稿": p.relative_to(VAULT).as_posix()})
        rec = done.setdefault(p.name, {})
        if code == 0:
            rec.update({"状态": "done", "笔记": mark.removeprefix("DONE:").strip(), "时间": now()})
            ok += 1
        elif code == 3:
            rec.update({"状态": "not_ready"})
        else:
            rec["失败"] = rec.get("失败", 0) + 1
            rec["状态"] = "fail"
            log(f"整理录音 {p.name}（第 {rec['失败']} 次）：{mark}", failed=True)
        DONE_FILE.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"整理了 {ok}/{len(todo)} 段录音"


def submitted() -> int:
    """审批台上提交了还没办的，加上用户直接在 待审清单.md 里勾了 [x] 的。"""
    out = CACHE / "决定.json"
    py("工具/决定.py", "list", "--json", out=out)
    try:
        n = len(json.loads(out.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        n = 0
    queue = SYS / "待审" / "待审清单.md"
    if queue.exists():
        n += len(re.findall(r"^[-*] \[[xX]\] ", queue.read_text(encoding="utf-8"), re.M))
    return n


def stage_decisions(cfg: dict) -> str:
    n = submitted()
    if not n:
        return "审批台没有新提交的"
    code, mark = run_task("办审批台")
    if code != 0:
        log(f"办审批台：{mark}", failed=True)
    py("工具/链接技能.py")  # 新建了技能的话接上（有的工具在沙箱里写不了 .agents/）
    return f"审批台 {n} 条：{mark}"


def pending_days(include_today: bool) -> list[dt.date]:
    """上次完成到哪天，就从下一天补到昨天（最多补 7 天）。"""
    last = None
    if (SYS / "日志.md").exists():
        for m in re.finditer(re.escape(MARK) + r"(\d{4}-\d{2}-\d{2})", (SYS / "日志.md").read_text(encoding="utf-8")):
            last = dt.date.fromisoformat(m.group(1))
    end = today() if include_today else today() - dt.timedelta(days=1)
    start = max(last + dt.timedelta(days=1) if last else end, end - dt.timedelta(days=6))
    days = []
    d = start
    while d <= end:
        days.append(d)
        d += dt.timedelta(days=1)
    if include_today and today() not in days:
        days.append(today())
    return days


def last_done() -> dt.date | None:
    if not (SYS / "日志.md").exists():
        return None
    found = re.findall(re.escape(MARK) + r"(\d{4}-\d{2}-\d{2})", (SYS / "日志.md").read_text(encoding="utf-8"))
    return dt.date.fromisoformat(found[-1]) if found else None


def stage_diary(days: list[dt.date]) -> str:
    notes = []
    for d in days:
        conv = CACHE / f"对话-{d}.md"
        py("工具/对话记录.py", d.isoformat(), str(conv), out=CACHE / "对话记录输出.txt")
        if not conv.exists():
            conv.write_text("（这一天没拿到对话记录）", encoding="utf-8")
        code, mark = run_task("随记", {"日期": d.isoformat(), "对话": conv.relative_to(VAULT).as_posix()})
        notes.append(f"{d}：{mark}")
        if code != 0:
            log(f"随记 {d}：{mark}", failed=True)
    return "；".join(notes) or "没有要补的日子"


def stage_features(cfg: dict) -> str:
    """配置里开着的附加功能：到期的决定进待审清单、处理稍后读、更新语义索引。晨报在导出之后单独跑。"""
    f = cfg.get("features", {})
    sk = SYS / "技能"
    notes = []
    if f.get("decisions_due", True) and (sk / "decide/scripts/due.py").exists():
        py(sk / "decide/scripts/due.py", "--to-queue", out=CACHE / "到期决定.txt")
        notes.append("到期的决定已查")
    rl = sk / "clip/scripts/readlater.py"
    if f.get("read_later", True) and rl.exists():
        out = CACHE / "稍后读.txt"
        py(rl, "list", out=out)
        pending = [ln for ln in out.read_text(encoding="utf-8", errors="replace").splitlines() if "http" in ln]
        if pending:
            code, mark = run_task("稍后读", {"上限": str(f.get("read_later_max", 10))})
            notes.append(f"稍后读 {len(pending)} 个：{mark}")
            if code != 0:
                log(f"稍后读：{mark}", failed=True)
    if f.get("semantic_index", False) and (sk / "search/scripts/semantic.py").exists():
        code = py(sk / "search/scripts/semantic.py", "index", out=CACHE / "语义索引.txt")
        notes.append("语义索引已更新" if code == 0 else "语义索引没更新（见 _系统/缓存/语义索引.txt）")
    return "；".join(notes) or "没开附加功能"


def stage_brief(cfg: dict) -> str:
    sk = SYS / "技能" / "morning-brief/scripts/brief.py"
    if not cfg.get("features", {}).get("morning_brief", True) or not sk.exists():
        return "没开晨报"
    return "晨报写好了" if py(sk, out=CACHE / "晨报输出.txt") == 0 else "晨报没写成（见 _系统/缓存/晨报输出.txt）"


def stage_export() -> str:
    bad = []
    for s in ("待审导出.py", "待办导出.py", "思考导出.py"):
        if (SYS / "工具" / s).exists() and py(f"工具/{s}", out=CACHE / f"{s}.txt") != 0:
            bad.append(s)
            log(f"更新审批台：{s} 出错，见 _系统/缓存/{s}.txt", failed=True)
    return "审批台已更新" + (f"（{', '.join(bad)} 出错）" if bad else "")


STAGES = ["分拣", "转写", "录音", "审批", "随记", "功能", "导出", "晨报"]


def main() -> int:
    args = sys.argv[1:]
    include_today = "--含今天" in args or "--today" in args
    only = set()
    if "--只" in args:
        only = set(args[args.index("--只") + 1].replace("，", ",").split(","))
    cfg = config()
    if "--补跑" in args:
        last = last_done()
        if last is None or last >= today() - dt.timedelta(days=1):
            print("不用补跑")
            return 0
        hh, mm = (int(x) for x in cfg["schedule"]["daily"].split(":"))
        if dt.datetime.now().time() < dt.time(hh, mm) and last >= today() - dt.timedelta(days=2):
            print("还没到今天的整理时间，到点会跑")
            return 0
    lock = CACHE / "每日整理.lock"
    CACHE.mkdir(parents=True, exist_ok=True)
    if lock.exists() and (dt.datetime.now().timestamp() - lock.stat().st_mtime) < 4 * 3600:
        print("上一轮每日整理还在跑，这次跳过")
        return 0
    lock.write_text(now(), encoding="utf-8")
    try:
        days = pending_days(include_today)
        print(f"== {now()} 开始每日整理")
        print(快照.commit("每日整理前") and "快照：已打" or "快照：跳过")
        results = {}
        plan = {
            "分拣": lambda: stage_sort(cfg),
            "转写": lambda: stage_transcribe(cfg),
            "录音": lambda: stage_recordings(cfg),
            "审批": lambda: stage_decisions(cfg),
            "随记": lambda: stage_diary(days),
            "功能": lambda: stage_features(cfg),
            "导出": stage_export,
            "晨报": lambda: stage_brief(cfg),
        }
        for name in STAGES:
            if only and name not in only:
                continue
            print(f"-- {name}")
            try:
                results[name] = plan[name]()
            except Exception as e:  # 一段出错不影响后面
                results[name] = f"出错：{e}"
                log(f"每日整理「{name}」：{e}", failed=True)
            print(results[name])
        if not only or "导出" in only:
            py("工具/决定.py", "meta", f"{now()} 整理：" + "；".join(f"{k} {v}" for k, v in results.items())[:300])
        快照.commit("每日整理后")
        summary = "；".join(f"{k}：{v}" for k, v in results.items())
        if not only and days:
            log(f"{MARK}{days[-1] if not include_today else today() - dt.timedelta(days=1)}。{summary}")
        else:
            log(f"【每日整理】（部分）{summary}")
        print(f"== {now()} 结束")
        return 0
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
