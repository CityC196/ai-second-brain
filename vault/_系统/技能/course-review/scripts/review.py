# /// script
# requires-python = ">=3.11"
# ///
"""课程复习追踪：按简化版 SM-2 算下次复习日期，列今天该复习的，出考前计划，导出 Anki。只用标准库。

追踪表是 课程/<课名>/复习追踪.md 里的一张 Markdown 表，一个知识点一行；脚本只改表里的格子，表外的字不动。

用法（在库根目录运行）：
  review.py init  <课程文件夹> [--exam YYYY-MM-DD]          建复习追踪.md（已有就只改考试日期）
  review.py add   <追踪文件> <知识点> [--chapter 章节] [--source "[[出处]]"]
  review.py grade <追踪文件> <知识点> <0-5> [--date D]       记一次作答得分，算下次复习
  review.py due   [追踪文件或课程文件夹…] [--date D] [--days N] [--json]
                                                             列到期的（不给路径就看 课程/*/复习追踪.md）
  review.py plan  <追踪文件> [--exam D] [--date D]           考前每天复习哪些
  review.py anki  <复习题文件…> --out <x.csv>                导出 Anki 能导入的 CSV

得分：5 又对又快；4 对，但想了一会儿或有小瑕疵；3 主要部分对；2 错了，看答案马上懂；1 错了，答案也半懂；0 完全不会。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

COLS = ["知识点", "章节", "掌握度", "上次得分", "连对", "间隔天数", "难度系数", "上次复习", "下次复习", "出处"]
FILE = "复习追踪.md"


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


# ---------- SM-2 ----------

def sm2(q: int, reps: int, interval: int, ef: float) -> tuple[int, int, float]:
    """简化版 SM-2。q<3 从头来（间隔 1 天，难度系数不变）；否则 1 天、6 天，之后乘难度系数。"""
    if not 0 <= q <= 5:
        raise ValueError("得分只能是 0–5")
    if q < 3:
        return 0, 1, ef
    reps += 1
    interval = 1 if reps == 1 else 6 if reps == 2 else max(1, round(interval * ef))
    ef = max(1.3, ef + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    return reps, interval, round(ef, 2)


def mastery(row: dict) -> str:
    if not row.get("上次得分"):
        return "没考过"
    q, reps = int(row["上次得分"]), int(row.get("连对") or 0)
    if q < 3:
        return "生"
    return "熟" if q >= 4 and reps >= 2 else "会"


# ---------- 表格读写 ----------

def split_row(line: str) -> list[str]:
    cells, buf, i = [], "", 0
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf += "\\|"
            i += 2
            continue
        if s[i] == "|":
            cells.append(buf.strip())
            buf = ""
        else:
            buf += s[i]
        i += 1
    cells.append(buf.strip())
    return cells


def cell(v) -> str:
    return str(v).replace("\n", " ").replace("|", "\\|").replace("\\\\|", "\\|")


class Tracker:
    def __init__(self, path: Path):
        self.path = path
        self.lines = path.read_text(encoding="utf-8").split("\n")
        self.head = next((i for i, ln in enumerate(self.lines) if ln.strip().startswith("|") and "知识点" in split_row(ln)), None)
        if self.head is None:
            raise SystemExit(f"{path} 里没找到带「知识点」列的表")
        self.cols = split_row(self.lines[self.head])
        self.rows: list[dict] = []
        i = self.head + 2
        while i < len(self.lines) and self.lines[i].strip().startswith("|"):
            vals = split_row(self.lines[i])
            self.rows.append({c: (vals[k] if k < len(vals) else "") for k, c in enumerate(self.cols)})
            i += 1
        self.end = i
        fm = re.search(r"^考试:\s*(\d{4}-\d{2}-\d{2})", "\n".join(self.lines[: self.head]), re.M)
        self.exam = dt.date.fromisoformat(fm[1]) if fm else None
        self.course = path.parent.name

    def find(self, name: str) -> dict | None:
        key = name.strip().replace("|", "\\|")
        return next((r for r in self.rows if r["知识点"] == key or r["知识点"] == name.strip()), None)

    def save(self) -> None:
        cols = self.cols + [c for c in COLS if c not in self.cols]
        body = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for r in self.rows:
            body.append("| " + " | ".join(cell(r.get(c, "")) if c != "知识点" else r.get(c, "") for c in cols) + " |")
        self.lines[self.head:self.end] = body
        self.end = self.head + len(body)
        self.path.write_text("\n".join(self.lines), encoding="utf-8")


def tracker_template(course: str, exam: str = "") -> str:
    return (f"---\n类型: 复习追踪\n课程: {course}\n考试: {exam}\n---\n# {course} 复习追踪\n\n"
            "一个知识点一行。「下次复习」由脚本按你答题的得分算（`review.py grade`）；想提前或推后，直接改那一格。\n\n"
            "| " + " | ".join(COLS) + " |\n|" + "---|" * len(COLS) + "\n")


# ---------- 命令 ----------

def cmd_init(folder: Path, exam: str | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / FILE
    if not p.exists():
        p.write_text(tracker_template(folder.name, exam or ""), encoding="utf-8")
    elif exam:
        text = p.read_text(encoding="utf-8")
        text = re.sub(r"^考试:.*$", f"考试: {exam}", text, count=1, flags=re.M) if re.search(r"^考试:", text, re.M) \
            else text.replace("---\n", f"---\n考试: {exam}\n", 1)
        p.write_text(text, encoding="utf-8")
    return p


def cmd_add(path: Path, name: str, chapter: str, source: str, today: dt.date) -> bool:
    t = Tracker(path)
    if t.find(name):
        return False
    t.rows.append({"知识点": cell(name.strip()), "章节": chapter, "掌握度": "没考过", "上次得分": "", "连对": "0", "间隔天数": "0",
                   "难度系数": "2.5", "上次复习": "", "下次复习": today.isoformat(), "出处": source})
    t.save()
    return True


def cmd_grade(path: Path, name: str, q: int, today: dt.date) -> dict:
    t = Tracker(path)
    r = t.find(name)
    if r is None:
        raise SystemExit(f"追踪表里没有「{name}」，先 add")
    reps, interval, ef = sm2(q, int(r.get("连对") or 0), int(r.get("间隔天数") or 0), float(r.get("难度系数") or 2.5))
    nxt = today + dt.timedelta(days=interval)
    if t.exam and today < t.exam - dt.timedelta(days=1) < nxt:  # 考前最后一天一定再看一遍
        nxt = t.exam - dt.timedelta(days=1)
    r.update({"上次得分": str(q), "连对": str(reps), "间隔天数": str(interval), "难度系数": f"{ef:.2f}",
              "上次复习": today.isoformat(), "下次复习": nxt.isoformat()})
    r["掌握度"] = mastery(r)
    t.save()
    return r


def trackers(paths: list[str], vault: Path) -> list[Path]:
    if not paths:
        return sorted((vault / "课程").glob(f"*/{FILE}"))
    out = []
    for p in map(Path, paths):
        out += [p] if p.is_file() else sorted(p.glob(f"**/{FILE}"))
    return out


def cmd_due(paths: list[Path], today: dt.date, days: int = 1) -> list[dict]:
    limit = today + dt.timedelta(days=max(days, 1) - 1)
    due = []
    for p in paths:
        t = Tracker(p)
        for r in t.rows:
            try:
                d = dt.date.fromisoformat(r.get("下次复习", "")[:10])
            except ValueError:
                continue
            if d <= limit:
                due.append({"课程": t.course, "知识点": r["知识点"], "章节": r.get("章节", ""), "掌握度": r.get("掌握度") or mastery(r),
                            "下次复习": d.isoformat(), "过期天数": max(0, (today - d).days), "追踪表": p.as_posix()})
    order = {"生": 0, "没考过": 1, "会": 2, "熟": 3}
    return sorted(due, key=lambda x: (x["下次复习"], order.get(x["掌握度"], 9), x["课程"]))


def cmd_plan(path: Path, today: dt.date, exam: dt.date | None) -> str:
    t = Tracker(path)
    exam = exam or t.exam
    if not exam:
        raise SystemExit("不知道考试日期：用 --exam 给，或写进追踪表的 frontmatter「考试:」")
    days = (exam - today).days
    if days < 1:
        raise SystemExit("考试就是今天或已经过了")
    passes = {"生": 3, "没考过": 2, "会": 2, "熟": 1}
    items = sorted(t.rows, key=lambda r: ({"生": 0, "没考过": 1, "会": 2, "熟": 3}.get(r.get("掌握度") or mastery(r), 9),
                                          float(r.get("难度系数") or 2.5)))
    slots: dict[int, list[str]] = {i: [] for i in range(days)}
    for idx, r in enumerate(items):
        n = min(passes.get(r.get("掌握度") or mastery(r), 2), days)
        for k in range(n):  # 均匀摊开，越生的看越多遍
            d = min(days - 1, (k * days) // n + (idx % max(1, days // n)))
            slots[d].append(r["知识点"])
    out = [f"# {t.course} 考前复习计划（{today} 到 {exam - dt.timedelta(days=1)}，考试 {exam}）", ""]
    for i in range(days):
        day = today + dt.timedelta(days=i)
        todo = list(dict.fromkeys(slots[i]))
        out.append(f"## {day}（还剩 {(exam - day).days} 天）")
        out += [f"- [ ] {x}" for x in todo] or ["- 机动：补前几天没做完的"]
        out.append("")
    return "\n".join(out)


def parse_questions(path: Path) -> list[dict]:
    """复习题文件：每题一个「## 题…」标题，题目正文，答案放在「> [!答案]-」折叠框里。"""
    text = path.read_text(encoding="utf-8")
    course = path.parent.parent.name if path.parent.name == "复习题" else path.parent.name
    chapter = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", path.stem).replace("复习题：", "").replace("复习题:", "").strip()
    out = []
    for block in re.split(r"^##\s+(?=题)", text, flags=re.M)[1:]:
        lines = block.split("\n")
        head = lines[0]
        point = (re.search(r"知识点[:：]\s*(.+)$", head) or [None, ""])[1].strip()
        q, a, in_ans = [], [], False
        for ln in lines[1:]:
            if re.match(r"^>\s*\[!答案\]", ln):
                in_ans = True
                continue
            if in_ans:
                if ln.startswith(">"):
                    a.append(ln[1:].strip())
                    continue
                break
            if re.match(r"^(你的作答|作答|批改)[:：]", ln):
                break
            q.append(ln)
        question, answer = "\n".join(q).strip(), "\n".join(a).strip()
        if question and answer:
            tags = " ".join(re.sub(r"\s+", "_", x) for x in (course, chapter, point) if x)
            out.append({"正面": question, "背面": answer, "标签": tags})
    return out


def cmd_anki(files: list[Path], out: Path) -> int:
    rows = [r for f in files for r in parse_questions(f)]
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as fh:
        fh.write("#separator:Comma\n#html:false\n#tags column:3\n")
        w = csv.writer(fh)
        for r in rows:
            w.writerow([r["正面"], r["背面"], r["标签"]])
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="课程复习追踪")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("folder"); p.add_argument("--exam")
    p = sub.add_parser("add"); p.add_argument("file"); p.add_argument("name"); p.add_argument("--chapter", default=""); p.add_argument("--source", default="")
    p = sub.add_parser("grade"); p.add_argument("file"); p.add_argument("name"); p.add_argument("score", type=int)
    p = sub.add_parser("due"); p.add_argument("paths", nargs="*"); p.add_argument("--days", type=int, default=1); p.add_argument("--json", action="store_true")
    p = sub.add_parser("plan"); p.add_argument("file"); p.add_argument("--exam")
    p = sub.add_parser("anki"); p.add_argument("files", nargs="+"); p.add_argument("--out", required=True)
    for sp in sub.choices.values():
        sp.add_argument("--date", help="今天的日期 YYYY-MM-DD")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.date) if a.date else dt.date.today()
    vault = vault_root()
    if a.cmd == "init":
        print(f"追踪表：{cmd_init(Path(a.folder), a.exam)}")
    elif a.cmd == "add":
        print("加好了" if cmd_add(Path(a.file), a.name, a.chapter, a.source, today) else f"「{a.name}」已经在表里")
    elif a.cmd == "grade":
        r = cmd_grade(Path(a.file), a.name, a.score, today)
        print(f"{r['知识点']}：得分 {a.score}，掌握度 {r['掌握度']}，下次复习 {r['下次复习']}（间隔 {r['间隔天数']} 天）")
    elif a.cmd == "due":
        due = cmd_due(trackers(a.paths, vault), today, a.days)
        if a.json:
            print(json.dumps(due, ensure_ascii=False, indent=1))
        elif not due:
            print("今天没有要复习的")
        else:
            for d in due:
                late = f"，过期 {d['过期天数']} 天" if d["过期天数"] else ""
                print(f"{d['课程']}｜{d['知识点']}｜{d['掌握度']}｜{d['下次复习']}{late}")
    elif a.cmd == "plan":
        print(cmd_plan(Path(a.file), today, dt.date.fromisoformat(a.exam) if a.exam else None))
    elif a.cmd == "anki":
        n = cmd_anki([Path(f) for f in a.files], Path(a.out))
        print(f"导出 {n} 题到 {a.out}（Anki：文件 → 导入，选这个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
