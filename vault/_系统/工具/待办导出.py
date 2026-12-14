#!/usr/bin/env python3
"""把 每周/待办清单.md 导出成审批台「待办」页的数据。

用法（在库的根目录运行）：python3 _系统/工具/待办导出.py
按小节认类别（标题里含这些字就算）：
  「想好再交给」→ design；「只能你做的」→ mine；「来做的」（助手来做的）→ claude；「长期」→ long；「做完的」→ done
「只能你做的」「想好再交给」下面的 ### 小标题仍算同一类。
标题以「【紧急】」开头的标成紧急。条目末尾的（……）是备注。
每条 `- [ ]` / `- [x]` 写成 _系统/数据/todos/<编号>.json，编号由内容算出（同一条内容编号不变）；清单里已经没有的旧文档删掉。
用户在页面上点「做完了」「想好了」、写的设计意见，存在 decisions/<编号>，助手处理时读回来照办。
库根目录：环境变量 VAULT，没有就用本文件往上两级。
"""
import hashlib
import json
import os
import re

ROOT = os.path.abspath(os.environ.get("VAULT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
SRC = os.path.join(ROOT, "每周/待办清单.md")
CATS = [("想好再交给", "design"), ("只能你做的", "mine"), ("来做的", "claude"), ("长期", "long"), ("做完的", "done")]


# ---------- 审批台的数据：_系统/数据/<集合>/<编号>.json（和 _系统/审批台/server.py 同一套存法） ----------
_SAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _fname(doc_id):
    return "".join(c if c in _SAFE else "".join("%%%02X" % b for b in c.encode("utf-8")) for c in doc_id) + ".json"


def sync(collection, docs):
    """把 {编号: 内容} 写进这个集合：内容变了才写（先写临时文件再改名），清单里没有的旧文档删掉。
    decisions 和 meta 是用户和助手写的，永远不删。返回 (写了几个, 删了几个)。"""
    folder = os.path.join(ROOT, "_系统", "数据", collection)
    os.makedirs(folder, exist_ok=True)
    keep, wrote, removed = set(), 0, 0
    for doc_id, obj in docs.items():
        name = _fname(doc_id)
        keep.add(name)
        path, text = os.path.join(folder, name), json.dumps(obj, ensure_ascii=False, indent=1) + "\n"
        try:
            with open(path, encoding="utf-8") as f:
                if f.read() == text:
                    continue
        except OSError:
            pass
        tmp = os.path.join(folder, f".{name}.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        wrote += 1
    if collection not in ("decisions", "meta"):
        for name in os.listdir(folder):
            if name.endswith(".json") and not name.startswith(".") and name not in keep:
                os.remove(os.path.join(folder, name))
                removed += 1
    return wrote, removed


def clean(s):
    s = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", s)
    s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
    return s.replace("`", "").replace("**", "").strip()


def parse(lines):
    cat, items = None, []
    for line in lines:
        line = line.rstrip("\n")
        if line.startswith("#"):
            cat = next((c for k, c in CATS if k in line), cat if line.startswith("### ") and cat in ("mine", "design") else None)
            continue
        m = re.match(r"^- (\[([ xX])\] )?(.+)$", line)
        if not m or not cat:
            continue
        text = clean(m.group(3))
        title, note = text, ""
        mm = re.match(r"^(.*?)（(.*)）$", text)
        if mm:
            title, note = mm.group(1).strip(), mm.group(2).strip()
        urgent = title.startswith("【紧急】")
        title = title.replace("【紧急】", "", 1).strip()
        tid = "todo-" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
        done = bool(m.group(2) and m.group(2).lower() == "x")
        items.append({"id": tid, "cat": "done" if done else cat, "title": title, "note": note, "urgent": urgent, "order": len(items)})
    return items


def main():
    lines = open(SRC, encoding="utf-8").read().splitlines() if os.path.exists(SRC) else []
    items = parse(lines)
    sync("todos", {it["id"]: it for it in items})
    cnt = {}
    for it in items:
        cnt[it["cat"]] = cnt.get(it["cat"], 0) + 1
    print("导出", len(items), "条：", cnt)


if __name__ == "__main__":
    main()
