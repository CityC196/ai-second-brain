#!/usr/bin/env python3
"""审批台上的决定：助手读和回写都用这个命令，不手改 _系统/数据/ 里的 JSON。

用法（在库的根目录运行）：
  python3 _系统/工具/决定.py list [--json]              列出用户已提交、还没处理的决定
  python3 _系统/工具/决定.py done <编号> "处理说明"      标成已处理；页面上显示「✓ 已处理」和这句说明
  python3 _系统/工具/决定.py meta "一句话"               记下这次整理的时间和一句说明
  python3 _系统/工具/决定.py day <日期> <JSON 文件|->     写某一天的「发生了什么」（days/<日期>），- 表示从标准输入读

days/<日期> 的格式：{"date", "did": [{"text", "kind": "录音"|"对话"}], "talks": [{"title", "kind", "points": [...], "open": [...]}]}
库根目录：环境变量 VAULT，没有就用本文件往上两级。
"""
import datetime
import json
import os
import re
import sys
from urllib.parse import unquote

ROOT = os.path.abspath(os.environ.get("VAULT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
DATA = os.path.join(ROOT, "_系统", "数据")
PREFIX = {"H": "话题候选", "T": "待办候选", "Z": "做法候选", "G": "观点候选", "L": "知识候选", "Q": "要问你的", "D": "打算删的"}

# ---------- 文档存取（和 _系统/审批台/server.py 同一套存法） ----------
_SAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _path(col, doc_id):
    return os.path.join(DATA, col, "".join(c if c in _SAFE else "".join("%%%02X" % b for b in c.encode("utf-8")) for c in doc_id) + ".json")


def read(col, doc_id):
    try:
        with open(_path(col, doc_id), encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def write(col, doc_id, obj):
    path = _path(col, doc_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = os.path.join(os.path.dirname(path), f".{os.path.basename(path)}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")
    os.replace(tmp, path)


def patch(col, doc_id, delta):
    cur = read(col, doc_id) or {}
    cur.update(delta)
    write(col, doc_id, cur)
    return cur


def docs(col):
    out = {}
    folder = os.path.join(DATA, col)
    if not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if name.startswith(".") or not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                obj = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(obj, dict):
            out[unquote(name[:-5])] = obj
    return out


# ---------- 时间 ----------

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def local_time(s):
    """页面写的是 UTC 时间（…Z），换成本机时间 YYYY-MM-DD HH:MM。"""
    if not s:
        return ""
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return s


# ---------- list ----------

def describe(doc_id, d, items, todos, thinking):
    """一条决定 → {编号, 类别, 标题, 意见: [...]}。"""
    kind, notes = d.get("kind", ""), []
    if doc_id.startswith("G-batch"):
        day = doc_id[len("G-batch-"):] if doc_id.startswith("G-batch-") else ""
        ids = d.get("ids") or []
        kept = [i for i in ids if (read("decisions", i) or {}).get("decision") == "有必要，存下来"]
        cat, title = "观点候选这批看完了", day or "全部"
        notes.append("点了「有必要」的：" + ("、".join(kept) or "没有"))
        notes.append("没点的（都不存）：" + ("、".join(i for i in ids if i not in kept) or "没有"))
    elif kind == "say" or doc_id.startswith("say-"):
        qid = d.get("qid") or ""
        if qid:
            node = ((thinking.get("graph") or {}).get("nodes") or {}).get(qid) or {}
            cat, title = "问题页上的看法", f"{qid} {node.get('title') or (thinking.get(qid) or {}).get('title', '')}".strip()
        else:
            cat, title = "这天你怎么看", d.get("date") or doc_id[4:]
        if d.get("seen") and not (d.get("text") or "").strip():
            notes.append("点了「这天看完了，收起来」")
    elif kind == "todo" or doc_id.startswith("todo-"):
        t = todos.get(doc_id) or {}
        cat, title = "待办", t.get("title", "（待办清单里已经没有这条）")
        if d.get("done"):
            notes.append("点了「做完了」")
        if d.get("handoff"):
            notes.append("点了「想好了」，交给助手做")
    else:
        it = items.get(doc_id) or {}
        cat = it.get("section") or PREFIX.get(doc_id[:1], "其他")
        title = it.get("title", "（待审清单里已经没有这条）")
    if d.get("decision"):
        notes.append("选了：" + d["decision"])
    for key, label in (("text", "说的"), ("comment", "意见"), ("design_note", "设计意见")):
        if (d.get(key) or "").strip():
            notes.append(f"{label}：{d[key].strip()}")
    return {"id": doc_id, "category": cat, "title": title, "notes": notes, "submitted_at": d.get("submitted_at", "")}


def cmd_list(args):
    items, todos, thinking = docs("items"), docs("todos"), docs("thinking")
    rows = [describe(i, d, items, todos, thinking) for i, d in docs("decisions").items()
            if d.get("submitted") is True and not d.get("applied")]
    rows.sort(key=lambda r: (r["submitted_at"], r["id"]))
    if "--json" in args:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    if not rows:
        print("没有已提交、还没处理的决定")
        return
    print(f"已提交、还没处理的决定 {len(rows)} 条：")
    for r in rows:
        print(f"\n[{r['id']}] {r['category']} · {r['title']}")
        for n in r["notes"]:
            print("  " + n.replace("\n", "\n    "))
        if r["submitted_at"]:
            print("  提交于：" + local_time(r["submitted_at"]))


# ---------- 其他命令 ----------

def cmd_done(args):
    if len(args) != 2 or not args[1].strip():
        sys.exit('用法：决定.py done <编号> "处理说明"')
    doc_id, note = args[0], args[1].strip()
    d = read("decisions", doc_id)
    if d is None:
        sys.exit(f"没有这个编号的决定：{doc_id}")
    if d.get("submitted") is not True:
        print(f"注意：{doc_id} 用户还没提交，照样标成已处理", file=sys.stderr)
    patch("decisions", doc_id, {"applied": True, "applied_note": note, "applied_at": now_iso()})
    print(f"{doc_id} 已标成处理完：{note}")


def cmd_meta(args):
    if len(args) != 1 or not args[0].strip():
        sys.exit('用法：决定.py meta "一句话"')
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    patch("meta", "status", {"generated_at": stamp, "note": args[0].strip()})
    print(f"已记下：{stamp} {args[0].strip()}")


def cmd_day(args):
    if len(args) != 2:
        sys.exit("用法：决定.py day <日期> <JSON 文件|->")
    date, src = args
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise ValueError
        datetime.date.fromisoformat(date)
    except ValueError:
        sys.exit(f"日期要写成 YYYY-MM-DD：{date}")
    try:
        obj = json.load(sys.stdin) if src == "-" else json.load(open(src, encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"读不了 {src}：{e}")
    if not isinstance(obj, dict):
        sys.exit("内容要是一个 JSON 对象")
    obj.setdefault("date", date)
    write("days", date, obj)
    print(f"已写入 days/{date}：{len(obj.get('did') or [])} 件事，{len(obj.get('talks') or [])} 段细聊")


def main():
    cmds = {"list": cmd_list, "done": cmd_done, "meta": cmd_meta, "day": cmd_day}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        sys.exit(__doc__)
    cmds[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    main()
