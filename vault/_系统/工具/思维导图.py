#!/usr/bin/env python3
"""把「我的思考」每个话题画成一块 Obsidian 白板，放进话题文件夹。

由 思考导出.py 调用，每次导出都重画 `<话题>/<话题> 思维导图.canvas`：卡片能点开对应的问题页、能拖。
树从左往右排，和审批台里的树一样：根问题是话题色的块，卡片写问题和「观点」第一行；
和别的话题相关的问题，卡片底下写「↔ 连着「某某话题」」。

Obsidian 白板不会自己撑高卡片，卡片高度要按 Obsidian 里的实际排版算，不然卡片装不下、互相叠住。
字号读 `.obsidian/appearance.json` 的 baseFontSize。
连线和卡片边框写死颜色：有的主题把白板默认色写成「r, g, b」，Obsidian 不认，默认色的线会看不见。
"""
import json
import os
import re

ROOT = os.path.abspath(os.environ.get("VAULT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
CANVAS_COL = ["5", "4", "2", "6", "1", "3"]  # Obsidian 白板的预设色：1 红 2 橙 3 黄 4 绿 5 青 6 紫
LINE, CARD = "#9f9d96", "#cecdc3"            # 连线、普通卡片边框的颜色（书页配色里的灰）
CW, GX, GY = 440, 120, 36                    # 卡片宽、列间距、上下两张卡片的间距
TEXTW, PADY = CW - 56, 16                    # 卡片里一行字能占的宽（在 Obsidian 里截图实测）、上下留白
SLACK = 12                                   # 估算误差的余量

OPEN = set("（「『《【“‘")                     # 不能放在行尾的标点
CLOSE = set("，。：；！？、）」』》】”’…")       # 不能放在行首的标点


def font_size():
    try:
        return int(json.load(open(os.path.join(ROOT, ".obsidian/appearance.json"))).get("baseFontSize") or 16)
    except (OSError, ValueError):
        return 16


def char_w(c, bold):
    """一个字占几个字号宽（汉字和全角标点 1 个字号，西文按字形粗分）。"""
    if ord(c) > 0x2E7F or c in OPEN or c in CLOSE or c == "—":
        return 1.0
    if c == " ":
        w = 0.3
    elif c in "iljI.,:;'!|()[]{}":
        w = 0.32
    elif c in "mwMW":
        w = 0.85
    elif c.isupper() or c.isdigit():
        w = 0.66
    else:
        w = 0.56
    return w * (1.08 if bold else 1)


def lines(s, fs, bold=False):
    """按浏览器的断行规则数行数：汉字之间能断，西文单词不拆，行首不放逗号句号、行尾不放左括号。"""
    width = TEXTW
    units, i = [], 0
    while i < len(s):
        if s[i] == " ":
            if units:
                units[-1][1] = True  # 这个单位后面跟着空格
            i += 1
            continue
        if ord(s[i]) > 0x2E7F or s[i] in OPEN or s[i] in CLOSE:
            j = i + 1
        else:
            j = i
            while j < len(s) and s[j] != " " and not (ord(s[j]) > 0x2E7F or s[j] in OPEN or s[j] in CLOSE):
                j += 1
        tok = s[i:j]
        if units and (tok[0] in CLOSE or (units[-1][0][-1] in OPEN and not units[-1][1])):
            units[-1][0] += tok
        else:
            units.append([tok, False])
        i = j
    n, cur = 1, 0.0
    for k, (tok, sp) in enumerate(units):
        w = sum(char_w(c, bold) for c in tok) * fs
        gap = char_w(" ", bold) * fs if k and units[k - 1][1] else 0
        if cur and cur + gap + w > width:
            n, cur = n + 1, 0.0
            gap = 0
        while w > width:  # 比一行还长的西文词会被硬拆
            w -= width
            n += 1
        cur += gap + w
    return n


def card(p, fs, link, short=None):
    """卡片的文字和高度。段落：话题简称（根问题才有）、问题、观点、连着哪些话题。"""
    lh, gap = fs * 1.5, fs  # 行高 1.5 倍、段落间距约一个字号（实测）
    view = re.sub(r"\s+", " ", p["now"][0]).strip() if p["now"] else ""
    paras, h = [], 0
    if short:
        paras.append(f"## {short}")
        h += lines(short, fs * 1.6, True) * fs * 1.6 * 1.3 + 15  # 二级标题：1.6 倍字号、行高 1.3、下边距 15
    paras.append(f"**[[{p['title']}]]**")
    h += lines(p["title"], fs, True) * lh
    if view:
        paras.append(view)
        h += gap + lines(view, fs) * lh
    if link:
        s = "↔ 连着" + "".join(f"「{t}」" for t in link)
        paras.append(s)
        h += gap + lines(s, fs) * lh
    return {"text": "\n\n".join(paras), "h": int(h + PADY * 2 + SLACK)}


def layout(root, kids, cards):
    """从左往右的树：每棵子树独占一条横带，父节点在孩子中间，不会和别的子树叠住。返回 {id: (x, y)}。"""
    need = {}

    def band(p):
        if p["id"] not in need:
            cs = kids.get(p["id"], [])
            inner = sum(band(c) for c in cs) + GY * (len(cs) - 1) if cs else 0
            need[p["id"]] = max(cards[p["id"]]["h"], inner)
        return need[p["id"]]

    pos = {}

    def put(p, depth, top):
        cs = kids.get(p["id"], [])
        pos[p["id"]] = (depth * (CW + GX), top + (band(p) - cards[p["id"]]["h"]) / 2)
        inner = sum(band(c) for c in cs) + GY * (len(cs) - 1) if cs else 0
        y = top + (band(p) - inner) / 2
        for c in cs:
            put(c, depth + 1, y)
            y += band(c) + GY

    put(root, 0, 0)
    return pos


def draw(pages, topics, src):
    byid = {p["id"]: p for p in pages}
    fs = font_size()
    kids = {}
    for p in pages:
        if p["parent"] in byid and byid[p["parent"]]["topic"] == p["topic"]:
            kids.setdefault(p["parent"], []).append(p)
    for v in kids.values():
        v.sort(key=lambda x: (x["order"], x["id"]))
    # 每个问题连着哪些别的话题（相关是双向的）
    other = {p["id"]: set() for p in pages}
    for p in pages:
        for r in p["related"]:
            q = byid.get(r["id"])
            if q and q["topic"] != p["topic"]:
                other[p["id"]].add(q["topic"])
                other[q["id"]].add(p["topic"])
    order = [t["name"] for t in topics]
    made = []
    for ti, t in enumerate(topics):
        root = byid.get(t["root"])
        if not root:
            continue
        mine = {p["id"] for p in pages if p["topic"] == t["name"]}
        short = t.get("short") or t["name"]
        cards = {i: card(byid[i], fs, sorted(other[i], key=order.index), short if i == root["id"] else None) for i in mine}
        sub = {k: [c for c in v if c["id"] in mine] for k, v in kids.items() if k in mine}
        pos = layout(root, sub, cards)
        # 不在根问题这棵树上的（上级缺了或在别的话题），接在树下面
        y = max(pos[i][1] + cards[i]["h"] for i in pos) + GY * 2
        for i in sorted(i for i in mine - set(pos) if byid[i]["parent"] not in mine):
            extra = layout(byid[i], sub, cards)
            for k, (x, yy) in extra.items():
                pos[k] = (x, yy + y)
            y = max(pos[k][1] + cards[k]["h"] for k in extra) + GY * 2
        nodes = [{"id": i, "type": "text", "text": cards[i]["text"], "x": int(x), "y": int(y), "width": CW, "height": cards[i]["h"],
                  "color": CANVAS_COL[ti % 6] if i == root["id"] else CARD} for i, (x, y) in pos.items()]
        edges = [{"id": f"e{pid}-{c['id']}", "fromNode": pid, "fromSide": "right", "toNode": c["id"], "toSide": "left",
                  "toEnd": "none", "color": LINE} for pid, cs in sub.items() if pid in pos for c in cs]
        path = os.path.join(src, t["name"], f"{t['name']} 思维导图.canvas")
        text = json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=1)
        try:
            with open(path, encoding="utf-8") as f:
                same = f.read() == text
        except OSError:
            same = False
        if not same:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        made.append(t["name"])
    return made
