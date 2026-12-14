#!/usr/bin/env python3
"""把 我的思考/ 导出成审批台「我的思考」页的数据，并重写 我的思考/我的思考 总览.md。

用法（在库的根目录运行）：python3 _系统/工具/思考导出.py
输出：_系统/数据/thinking/graph.json（话题和问题的网）、thinking/<编号>.json（每页内容），审批台直接读；已经没有的旧问题页删掉。
另外在库里写四样：
- 每个问题页末尾重写「## 连着」（上一层、下一层、相关，都是链接），Obsidian 的关系图谱靠它画网；根问题页多一行指向本话题的白板。
- 每个话题一块树状白板 `<话题>/<话题> 思维导图.canvas`（思维导图.py 画）。
- 关系图入口 `我的思考 关系图.thinkmap`（没有才建），Obsidian 里由「我的思考图」插件读上面的 thinking/ 画成和审批台一样的图。
- `我的思考 总览.md`。
库根目录：环境变量 VAULT，没有就用本文件往上两级。
"""
import datetime
import json
import os
from pathlib import Path
import re
import sys

ROOT = os.path.abspath(os.environ.get("VAULT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
SRC = os.path.join(ROOT, "我的思考")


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


def write_if_changed(path, text):
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def unlink(s):
    s = re.sub(r"\[\[([^\]|#]+)(?:#[^\]|]*)?\|([^\]]+)\]\]", r"\2", s or "")
    s = re.sub(r"\[\[([^\]|#]+)(?:#[^\]]*)?\]\]", r"\1", s)
    return s.strip()


def parse(path):
    text = open(path, encoding="utf-8").read()
    fm, body = {}, text
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip()
        body = m.group(2)
    title, secs, sec, entry = "", {}, None, None
    for line in body.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            sec = line[3:].strip()
            secs[sec] = {"entries": [], "lines": [], "text": []}
            entry = None
            continue
        if not sec:
            continue
        if line.startswith("### "):
            entry = {"_head": line[4:].strip()}
            secs[sec]["entries"].append(entry)
            continue
        kv = re.match(r"^- ([^:：]{1,10})[:：]\s?(.*)$", line)
        if entry is not None and kv:
            entry[kv.group(1).strip()] = unlink(kv.group(2).strip())
        elif line.startswith("- "):
            secs[sec]["lines"].append(unlink(line[2:]))
        elif line.strip():
            secs[sec]["text"].append(unlink(line.strip()))
    return fm, title, secs


def related(s):
    out = []
    for part in re.split(r"[;；]", s or ""):
        m = re.match(r"\s*(p\d+)\s*(?:[（(](.*)[)）])?", part)
        if m:
            why = (m.group(2) or "").strip()
            # 相关分几种：写在括号开头「类型：为什么」
            ty = ""
            mt = re.match(r"(同一个问题|同一种追问|同一种结构|例子或应用|前提|你自己连的)：(.*)", why)
            if mt:
                ty, why = mt.group(1), mt.group(2)
            out.append({"id": m.group(1), "why": why, "type": ty})
    return out


def page(path, topic):
    fm, title, secs = parse(path)
    g = lambda k: secs.get(k, {"entries": [], "lines": [], "text": []})
    now = g("观点")
    timeline = [{"head": e["_head"], "view": e.get("看法", ""), "cause": e.get("起因", ""), "evidence": e.get("证据", ""),
                 "relation": e.get("和之前的关系", "")} for e in g("我的看法时间轴")["entries"]]
    base = lambda k: [{"claim": e.get("观点", ""), "quote": e.get("原话", "").strip("「」"), "source": e.get("出处", ""),
                       "occasion": e.get("场合", ""), "type": e.get("类型", ""), "who": e.get("谁", ""),
                       "context": e.get("背景", ""), "examples": e.get("例子", "")} for e in g(k)["entries"]]
    return {"id": fm.get("编号", ""), "topic": fm.get("话题", topic), "parent": fm.get("上级", "").strip() or None, "stage": fm.get("环节", ""), "order": int(fm.get("顺序", "0") or 0),
            "level": fm.get("层级", ""), "title": title, "short": fm.get("简称", ""), "updated": fm.get("更新", ""),
            "related": related(fm.get("相关", "")), "now": now["lines"] + now["text"], "timeline": timeline,
            # 每个人一节「<真名>怎么说」，按出现顺序
            "voices": [{"who": k[:-3], "items": base(k)} for k in secs if k.endswith("怎么说") and base(k)],
            "open": g("还没想清楚的")["lines"],
            "file": Path(os.path.relpath(path, ROOT)).as_posix()}


def write_links(pages, byid, boards):
    """在每个问题页末尾重写「## 连着」：上一层、下一层、相关的问题，都写成 [[链接]]。
    Obsidian 自带的关系图谱按这些链接把「我的思考」画成网。
    boards：{根问题编号: 话题名}，根问题页多一行链到这个话题的白板，从图谱点进去就能看树。"""
    kids = {}
    for p in pages:
        if p["parent"] in byid:
            kids.setdefault(p["parent"], []).append(p)
    for p in pages:
        lines = ["## 连着", ""]
        if p["id"] in boards:
            lines.append(f"- 这个话题的树：[[{boards[p['id']]} 思维导图.canvas]]")
        if p["parent"] in byid:
            lines.append(f"- 上一层：[[{byid[p['parent']]['title']}]]")
        for c in sorted(kids.get(p["id"], []), key=lambda x: (x["order"], x["id"])):
            lines.append(f"- 下一层：[[{c['title']}]]")
        for r in p["related"]:
            if r["id"] in byid:
                lines.append(f"- 相关：[[{byid[r['id']]['title']}]]" + (f"（{(r.get('type') + '：') if r.get('type') else ''}{r['why']}）" if r["why"] else ""))
        path = os.path.join(ROOT, p["file"])
        text = open(path, encoding="utf-8").read()
        text = re.sub(r"\n## 连着\n.*\Z", "\n", text, flags=re.S).rstrip("\n") + "\n\n" + "\n".join(lines) + "\n"
        write_if_changed(path, text)


def main():
    pages = []
    if os.path.isdir(SRC):
        for topic in sorted(os.listdir(SRC)):
            d = os.path.join(SRC, topic)
            if not os.path.isdir(d) or topic == "决策":  # 决策日志（decide 技能）不是问题树
                continue
            for f in sorted(os.listdir(d)):
                if f.endswith(".md"):
                    p = page(os.path.join(d, f), topic)
                    if re.fullmatch(r"p\d+", p["id"] or ""):
                        pages.append(p)
                    else:
                        print("跳过（没有合法编号）：", p["file"])
    ids = {p["id"] for p in pages}
    for p in pages:
        if p["parent"] and not re.fullmatch(r"p\d+", p["parent"]):
            p["parent"] = None
    topics = []
    for name in sorted({p["topic"] for p in pages}, key=lambda n: min(int(p["id"][1:]) for p in pages if p["topic"] == n)):
        mine = [p for p in pages if p["topic"] == name]
        roots = [p for p in mine if not p["parent"] or p["parent"] not in ids]
        topics.append({"id": "t" + str(len(topics) + 1), "name": name, "root": roots[0]["id"] if roots else mine[0]["id"],
                       "short": (roots[0]["short"] if roots else "") or name})
    tid = {t["name"]: t["id"] for t in topics}
    seen, rel = set(), []
    for p in pages:
        for r in p["related"]:
            k = tuple(sorted((p["id"], r["id"])))
            if r["id"] in ids and k not in seen:
                seen.add(k)
                rel.append({"a": p["id"], "b": r["id"], "why": r["why"], "type": r.get("type", "")})
    graph = {"topics": topics, "related": rel,
             "nodes": {p["id"]: {"topic": tid[p["topic"]], "parent": p["parent"] if p["parent"] in ids else None, "title": p["title"],
                                 "level": p["level"], "order": p["order"], "views": len(p["timeline"]),
                                 "view": (p["now"][0] if p["now"] else "")} for p in pages}}
    docs = {"graph": graph}
    docs.update({p["id"]: p for p in pages})
    sync("thinking", docs)
    # 总览
    today = datetime.date.today().isoformat()
    # 每个话题一块 Obsidian 树状白板
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.dont_write_bytecode = True  # 不在库里留 __pycache__
    import 思维导图
    made = set(思维导图.draw(pages, topics, SRC))
    # 关系图的入口文件：Obsidian 里的「我的思考图」插件打开它，画和审批台一模一样的图
    MAP = "我的思考 关系图.thinkmap"
    if os.path.isdir(SRC) and not os.path.exists(os.path.join(SRC, MAP)):
        write_if_changed(os.path.join(SRC, MAP),
            "这个文件是「我的思考」关系图的入口，在 Obsidian 里由「我的思考图」插件（.obsidian/plugins/thinking-map）画成和审批台一样的图。\n"
            "图的数据读 _系统/数据/thinking/，这个文件的内容不用改。\n")
    lines = ["# 我的思考 总览", "", f"由 `_系统/工具/思考导出.py` 按问题页自动生成，不要手改。最后生成：{today}。", "",
             f"关系图（和审批台「我的思考」一样）：[[{MAP}]]", ""]
    kids = {}
    for p in pages:
        kids.setdefault(p["parent"] if p["parent"] in ids else None, []).append(p)
    for v in kids.values():
        v.sort(key=lambda x: (x["order"], x["id"]))
    byid = {p["id"]: p for p in pages}

    def walk(p, depth):
        now = "；".join(p["now"]) or "（还没有）"
        lines.append("  " * depth + f"- [[{p['title']}]]（{p['level'] or '未分层'}）：{now}" + (f"（看法 {len(p['timeline'])} 条）" if p["timeline"] else ""))
        for c in kids.get(p["id"], []):
            walk(c, depth + 1)
    for t in topics:
        lines += [f"## {t['name']}", ""]
        if t["name"] in made:
            lines += [f"树状白板（卡片能点开问题页）：[[{t['name']} 思维导图.canvas]]", ""]
        walk(byid[t["root"]], 0)
        for p in pages:
            if p["topic"] == t["name"] and p["id"] != t["root"] and (not p["parent"] or p["parent"] not in ids):
                walk(p, 0)
        lines.append("")
    if pages:
        write_if_changed(os.path.join(SRC, "我的思考 总览.md"), "\n".join(lines) + "\n")
        write_links(pages, byid, {t["root"]: t["name"] for t in topics if t["name"] in made})
    print(f"话题 {len(topics)} 个，问题页 {len(pages)} 个，关联 {len(rel)} 条；总览已重写")


if __name__ == "__main__":
    main()
