#!/usr/bin/env python3
"""待审清单的管家：补编号和提出日期、收过期的、去掉拒过的、重算条数表，再导出成审批台「复盘」页的数据。

用法（在库的根目录运行）：
  python3 _系统/工具/待审导出.py                    整理清单并导出
  python3 _系统/工具/待审导出.py 拒 Z26 G52 -m 原因   用户否掉的：从清单拿走，记进 _系统/待审/不再提.jsonl，再导出

七类候选走同一套：
- 往清单里加候选的人只管在对应的「## 类别」下面写 `- [ ] 一句话`，补充说明写在缩进的 `  - ` 行里；不用编号，不用改条数表。
- 本脚本每次运行：给没编号的条目补编号（各类前缀见 PREFIX，用过的最大号记在 _系统/待审/编号.json，不重用）；
  给没有「提出」日期的补上当天；给没有「哪天」（出自哪天的事，审批台按它把候选放进那天的页面）的补上提出日期的前一天；提出超过 EXPIRE_DAYS 天还没定的挪进清单末尾的「## 过期」，不再导出；
  标题和「不再提」里某条一样的直接拿掉（话题候选除外：同一个主题以后又被认真聊到可以再问）；重写开头的条数表。
- 导出：每条一个 _系统/数据/items/<编号>.json，审批台直接读；清单里已经没有的旧文档删掉。
- 像条目却认不出的行会报错、不导出，不会悄悄丢掉。
库根目录：环境变量 VAULT，没有就用本文件往上两级。日期按本机时区。
"""
import datetime
import difflib
import json
import os
import re
import sys

ROOT = os.path.abspath(os.environ.get("VAULT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
SRC = os.path.join(ROOT, "_系统/待审/待审清单.md")
COUNTER = os.path.join(ROOT, "_系统/待审/编号.json")
REJECTED = os.path.join(ROOT, "_系统/待审/不再提.jsonl")
LOG = os.path.join(ROOT, "_系统/日志.md")
EXPIRE_DAYS = 14
EXPIRED = "过期"
PREFIX = {"话题候选": "H", "待办候选": "T", "做法候选": "Z", "观点候选": "G", "知识候选": "L", "要问你的": "Q", "打算删的": "D"}
SECTIONS = tuple(PREFIX)
OPTIONS = {
    "话题候选": ["建这个话题", "挂到已有的话题", "不建"],
    "待办候选": ["加进待办", "不做"],
    "做法候选": ["对，照这样写进去", "不要"],
    "观点候选": ["有必要，存下来"],
    "知识候选": ["会了", "看过，不熟", "不用记"],
    "要问你的": [],
    "打算删的": ["删", "留着"],
}
HEAD = re.compile(r"^## (?:[一二三四五六七]、)?(\S+)")
ITEM = re.compile(r"^[-*] (?:\[[ xX]\] )?\*\*([HTZGLQD]\d+)\*\*[\s:：]*(.*)$")
LOOSE = re.compile(r"^[-*] (?:\[[ xX]\] )?\**([HTZGLQD]\d+)\**[\s:：]+(.*)$")  # 编号没加粗
BARE = re.compile(r"^[-*] (?:\[[ xX]\] )?(.+)$")  # 没编号
PROPOSED = re.compile(r"^\s+[-*] 提出[:：]\s*(\d{4}-\d{2}-\d{2})")
DAY = re.compile(r"^\s+[-*] 哪天[:：]\s*(\d{4}-\d{2}-\d{2})")
TODAY = datetime.date.today()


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
    return s.replace("**", "").replace("`", "").strip()


def norm(s):
    return re.sub(r"[\s，。、；：:,.!！?？「」“”\"'（）()【】\[\]*`]+", "", clean(s))


def read_rejected():
    out = []
    if os.path.exists(REJECTED):
        for line in open(REJECTED, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def load_counter(lines):
    """用过的最大编号。文件不在时从清单、日志、不再提里扫一遍建出来。"""
    if os.path.exists(COUNTER):
        c = json.load(open(COUNTER, encoding="utf-8"))
    else:
        c = {}
        text = "\n".join(lines) + "\n" + (open(LOG, encoding="utf-8").read() if os.path.exists(LOG) else "")
        text += "\n" + " ".join(r.get("id", "") for r in read_rejected())
        for p, n in re.findall(r"(?<![A-Za-z0-9])([HTZGLQD])(\d{1,4})(?![A-Za-z0-9])", text):
            c[p] = max(c.get(p, 0), int(n))
    for p in PREFIX.values():
        c.setdefault(p, 0)
    return c


def parse(lines):
    """认出每个条目占哪几行。返回 (条目列表, 认不出的行)。条目的 id 可能是 None（还没编号）。"""
    items, bad, section, group, cur = [], [], None, "", None
    for n, line in enumerate(lines):
        m = HEAD.match(line)
        if m:
            name = m.group(1)
            section = name if name in SECTIONS or name == EXPIRED else None
            group, cur = "", None
            continue
        if not section:
            continue
        if line.startswith("### "):
            group, cur = clean(line[4:]), None
            continue
        if line.startswith(("- ", "* ")):
            m = ITEM.match(line) or LOOSE.match(line)
            if m:
                iid, title = m.group(1), m.group(2)
            else:
                iid, title = None, BARE.match(line).group(1)
            if not title.strip():
                bad.append(f"第 {n + 1} 行没有内容：{line.strip()[:60]}")
                continue
            if iid and section != EXPIRED and iid[0] != PREFIX[section]:
                bad.append(f"第 {n + 1} 行：{iid} 放在了「{section}」下面，前缀对不上")
                continue
            if iid is None and section == EXPIRED:
                bad.append(f"第 {n + 1} 行：过期区里的条目没有编号：{line.strip()[:60]}")
                continue
            cur = {"id": iid, "section": section, "group": group, "title": title.strip(), "start": n, "end": n + 1,
                   "done": bool(re.match(r"^[-*] \[[xX]\]", line)), "proposed": None, "day": None, "detail": []}
            items.append(cur)
            continue
        if cur and (line.startswith((" ", "\t")) or line.strip() == ""):
            if line.strip():
                cur["end"] = n + 1
                m = PROPOSED.match(line)
                d = DAY.match(line)
                if m:
                    cur["proposed"] = datetime.date.fromisoformat(m.group(1))
                elif d:
                    cur["day"] = datetime.date.fromisoformat(d.group(1))
                elif re.match(r"^\s+[-*] ", line):
                    cur["detail"].append(clean(re.sub(r"^\s+[-*] ", "", line)))
            continue
        if line.strip():
            cur = None
    ids = [it["id"] for it in items if it["id"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        bad.append("编号重复：" + "、".join(dup))
    return items, bad


def id_range(ids):
    if not ids:
        return "—"
    nums = sorted(int(i[1:]) for i in ids)
    p = ids[0][0]
    return f"{p}{nums[0]}" if len(nums) == 1 else (f"{p}{nums[0]}–{p}{nums[-1]}" if nums[-1] - nums[0] + 1 == len(nums) else "、".join(f"{p}{n}" for n in nums))


def tidy(lines, reject_ids=(), reason=""):
    """整理清单，返回 (新的行, 要导出的条目, 报告)。"""
    items, bad = parse(lines)
    if bad:
        return None, None, bad
    notes, counter, rejected = [], load_counter(lines), read_rejected()
    known = {it["id"] for it in items if it["id"]}
    missing = [i for i in reject_ids if i not in known]
    if missing:
        return None, None, ["清单里没有这些编号：" + "、".join(missing)]
    seen = {norm(r.get("title", "")) for r in rejected if r.get("kind") != "话题候选"}
    drop, expire, new_rejects, edits = set(), [], [], {}
    for it in items:
        if it["section"] == EXPIRED:
            continue
        if it["id"] in reject_ids:
            new_rejects.append({"id": it["id"], "kind": it["section"], "title": clean(it["title"]), "date": TODAY.isoformat(), "reason": reason})
            drop.add(it["start"])
            continue
        if it["section"] != "话题候选" and norm(it["title"]) in seen and not it["done"]:
            drop.add(it["start"])
            notes.append(f"拿掉一条以前拒过的：{clean(it['title'])[:40]}")
            continue
        if it["id"] is None:
            p = PREFIX[it["section"]]
            counter[p] += 1
            it["id"] = f"{p}{counter[p]}"
            notes.append(f"补编号 {it['id']}：{clean(it['title'])[:30]}")
        else:
            p = it["id"][0]
            counter[p] = max(counter[p], int(it["id"][1:]))
        edits[it["start"]] = f"- [{'x' if it['done'] else ' '}] **{it['id']}** {it['title']}"
        if it["proposed"] is None:
            it["proposed"], it["add_date"] = TODAY, True
        if it["day"] is None:  # 每日整理半夜跑，提出那天整理的是前一天的事
            it["day"], it["add_day"] = it["proposed"] - datetime.timedelta(days=1), True
        if not it["done"] and (TODAY - it["proposed"]).days > EXPIRE_DAYS:
            expire.append(it)
        else:
            for r in rejected:
                if r.get("kind") == it["section"] and it["section"] != "话题候选" and \
                        difflib.SequenceMatcher(None, norm(r.get("title", "")), norm(it["title"])).ratio() >= 0.8:
                    notes.append(f"{it['id']} 很像以前拒过的 {r.get('id')}「{r.get('title', '')[:30]}」：确认是同一条就用「拒」拿掉")
                    break
    by_start = {it["start"]: it for it in items}
    out, moved, n = [], [], 0
    while n < len(lines):
        it = by_start.get(n)
        if it is None:
            out.append(lines[n])
            n += 1
            continue
        block = [edits.get(n, lines[n])] + lines[n + 1:it["end"]]
        if it.get("add_date"):
            block.insert(1, f"  - 提出：{it['proposed'].isoformat()}")
        if it.get("add_day"):
            k = next((j for j, l in enumerate(block) if PROPOSED.match(l)), 0)
            block.insert(k + 1, f"  - 哪天：{it['day'].isoformat()}")
        if n in drop:
            pass
        elif it in expire:
            moved.append(block + [f"  - 过期：{TODAY.isoformat()}（原来在「{it['section']}」）"])
            notes.append(f"过期 {it['id']}：{clean(it['title'])[:30]}")
        else:
            out.extend(block)
        n = it["end"]
    if moved:
        if not any(HEAD.match(l) and HEAD.match(l).group(1) == EXPIRED for l in out):
            out += ["", f"## {EXPIRED}", "", f"提出超过 {EXPIRE_DAYS} 天还没定的收在这里，不再出现在审批台上，不算通过也不算否掉。你说捞回哪条，就挪回原来的类别。", ""]
        for block in moved:
            out.extend(block)
    out = [l for i, l in enumerate(out) if l.strip() or i == 0 or out[i - 1].strip()]  # 连着的空行只留一行
    live = [it for it in items if it["section"] != EXPIRED and it["start"] not in drop and it not in expire]
    # 条数表：只改「编号」「现在几条」两格
    for i, line in enumerate(out):
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("|") else []
        if len(cells) >= 3 and cells[0] in SECTIONS:
            ids = [it["id"] for it in live if it["section"] == cells[0] and not it["done"]]
            cells[1], cells[2] = id_range(ids), str(len(ids))
            out[i] = "| " + " | ".join(cells) + " |"
    json.dump(counter, open(COUNTER, "w", encoding="utf-8"), ensure_ascii=False)
    if new_rejects:
        with open(REJECTED, "a", encoding="utf-8") as f:
            for r in new_rejects:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        notes.append("记进不再提：" + "、".join(r["id"] for r in new_rejects))
    return out, live, notes


def export(items):
    todo = [it for it in items if not it["done"]]
    docs = {it["id"]: {"id": it["id"], "section": it["section"], "title": clean(it["title"]),
                       "body": ([f"来自：{it['group']}"] if it["group"] else []) + it["detail"],
                       "options": OPTIONS[it["section"]], "group": it["group"], "order": order, "day": it["day"].isoformat()}
            for order, it in enumerate(todo)}
    sync("items", docs)
    return todo


def main():
    args = sys.argv[1:]
    reject_ids, reason = [], ""
    if args and args[0] == "拒":
        rest = args[1:]
        if "-m" in rest:
            k = rest.index("-m")
            reason, rest = " ".join(rest[k + 1:]), rest[:k]
        reject_ids = rest
        if not reject_ids:
            sys.exit("用法：待审导出.py 拒 <编号…> [-m 原因]")
    elif args:
        sys.exit(__doc__)
    if not os.path.exists(SRC):
        sync("items", {})
        print("还没有待审清单（_系统/待审/待审清单.md），审批台上没有候选")
        return
    lines = open(SRC, encoding="utf-8").read().splitlines()
    out, live, notes = tidy(lines, reject_ids, reason)
    if out is None:
        print("待审清单有问题，没有导出。照下面改好再跑（条目写成 `- [ ] 一句话`，说明写在缩进行里）：", file=sys.stderr)
        print("\n".join(notes), file=sys.stderr)
        sys.exit(1)
    if out != lines:
        tmp = SRC + ".tmp"
        open(tmp, "w", encoding="utf-8").write("\n".join(out) + "\n")
        os.replace(tmp, SRC)
    todo = export(live)
    counts = {}
    for it in todo:
        counts[it["section"]] = counts.get(it["section"], 0) + 1
    print("导出", len(todo), "条：", "，".join(f"{k} {v}" for k, v in counts.items()) or "没有待定的")
    if todo:
        oldest = min(todo, key=lambda it: it["proposed"])
        print(f"最老的一条：{oldest['id']}，{oldest['proposed'].isoformat()} 提出，已经 {(TODAY - oldest['proposed']).days} 天；满 {EXPIRE_DAYS} 天没定会收进过期")
    recent = []
    for line in out:
        m = re.match(r"^\s+[-*] 过期[:：]\s*(\d{4}-\d{2}-\d{2})", line)
        if m and (TODAY - datetime.date.fromisoformat(m.group(1))).days <= 7:
            recent.append(m.group(1))
    total = sum(1 for it in parse(out)[0] if it["section"] == EXPIRED)
    print(f"过期区 {total} 条，其中最近 7 天过期 {len(recent)} 条")
    for note in notes:
        print("·", note)


if __name__ == "__main__":
    main()
