#!/usr/bin/env python3
"""库体检：周报「库本身的体检」一节用的确定性检查。只用标准库。

用法：
  库体检.py              简短报告，每项最多列 8 个例子
  库体检.py --all        列全
  库体检.py <库的路径>   查别的库（默认查本脚本所在的库；也可以设环境变量 VAULT）

只读，不改库里任何文件；结果打印到屏幕；退出码恒为 0（某一项出错也只在报告里写一行）。
不查 .obsidian、.trash、.git 等点开头的文件夹和文件。文件名一律先做 Unicode NFC 规范化
（macOS 的文件名可能是 NFD，不规范化会和链接对不上）。

各项查什么：
1. 断链：.md 里的 Obsidian 双链 [[…]]、![[…]] 和 Markdown 链接 [文字](路径)。照 Obsidian 的解析：
   去掉 |别名、#标题、^块；可以只写文件名（哪个文件夹里同名的都算）、带路径（从库根或当前文件夹算）、
   不带 .md；大小写不敏感。Markdown 链接先做 %xx 解码；网址、#锚点、mailto 这类不查。
   代码块和行内代码里的不算。不查缓存、打算删的、做法库的 evals、录音文字稿（原始层）里的链接。
2. 规则里指向不存在的路径：AGENTS.md、CLAUDE.md、GEMINI.md、我的规则.md、_系统/规则/、
   _系统/工具/任务/、技能的 SKILL.md 里反引号包着的路径。第一段是库根下已有的文件夹或文件才按库根算；
   技能里第一段是技能文件夹下已有子文件夹的按技能文件夹算；别的（命令参数、别处的路径）不判断。
   带 < > { } * … YYYY 这类占位的跳过；配置、缓存、文字稿这类跑起来才生成的（RUNTIME_PATHS）不算。命令（如 `uv run _系统/工具/x.py <日期>`）按空白拆开逐个查。
3. 孤立页：没有任何别的笔记用链接指向的 .md，按顶层文件夹报数量。课程/、个人资料/、做法库/、_系统/、
   录音收件箱/ 不算（本来不靠链接组织）；入口页（… 总览.md、… 档案.md、根目录文件、名字表、待办清单）不算。
4. 原话核对：我的思考/ 问题页里每条「- 原话：…」，往下找同一小节的「- 出处：[[笔记]]」，
   原话要能在出处笔记里找到。比对时去掉空白和引号，出处里文字稿每行开头的「[时:分] 说话人：」也去掉；
   原话里用「／」「……」隔开的分段比对，每段都要找得到。没有出处链接、出处笔记不存在的各列一类。
5. 最近 7 天没跑成的：_系统/日志.md 里行首日期在这 7 天内、带「【没跑成】步骤名」的行。
6. 文件名不合规（AGENTS.md 铁律 9）：数字编号开头；带 ~；带 Windows 不允许的字符 < > : " / \\ | ? *、
   以空格或点结尾、CON/NUL 这类保留名；笔记和文件夹名里的日期不是 YYYY-MM-DD 或不在开头；
   重名的 .md（README.md、SKILL.md、每周的 周报.md 彼此重名不算，_系统/ 和 做法库/ 里的不算）。
   另报不该放进库的：代码仓库（子文件夹里的 .git）、.venv / node_modules / __pycache__、超过 50MB 的
   文件（录音收件箱和 _系统/录音/ 里的音频不算）。
7. 规则太长：AGENTS.md、我的规则.md、_系统/规则/*.md、技能的 SKILL.md 超过 200 行的。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import unicodedata
import urllib.parse
from collections import defaultdict

args = [a for a in sys.argv[1:] if not a.startswith("--")]
if args:
    os.environ["VAULT"] = os.path.abspath(args[0])
sys.dont_write_bytecode = True  # 不在库里留 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from 公共 import VAULT as _VAULT  # noqa: E402
except Exception:  # 公共.py 坏了也照样体检
    _VAULT = os.environ.get("VAULT") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

VAULT = str(_VAULT)
LIMIT = None if "--all" in sys.argv[1:] else 8
RULE_MAX_LINES = 200
BIG_MB = 50

# 链接、原话不查的子树（库内相对路径前缀）
NOISE_PREFIXES = ("_系统/缓存/", "_系统/待审/打算删的/", "_系统/录音/文字稿/")
EVALS_RE = re.compile(r"^做法库/[^/]+/evals/")
ORPHAN_EXEMPT = ("课程/", "个人资料/", "做法库/", "_系统/", "录音收件箱/")
ORPHAN_ENTRY_RE = re.compile(r"( 总览| 档案)\.md$|(^|/)(README|AGENTS|CLAUDE|GEMINI|名字表|待办清单)\.md$")
ROOT_RULES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "我的规则.md")


def nfc(s):
    return unicodedata.normalize("NFC", s)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def is_noise(rel):
    return rel.startswith(NOISE_PREFIXES) or bool(EVALS_RE.match(rel))


def show(items):
    items = list(items)
    shown = items if LIMIT is None else items[:LIMIT]
    out = ["  - " + s for s in shown]
    if len(items) > len(shown):
        out.append("  - ……还有 %d 处（--all 列全）" % (len(items) - len(shown)))
    return out


# ---------- 扫一遍库 ----------

FILES, DIRS, MD_FILES, TOP_ENTRIES = [], [], [], set()
FILESET_LOWER = set()
BY_NAME = defaultdict(list)  # 小写文件名（带扩展名）-> 路径
LINKS = {}  # 源文件 -> [去掉别名标题后的目标]


def walk_vault():
    files, dirs = [], []
    for root, dnames, fnames in os.walk(VAULT):
        dnames[:] = [d for d in dnames if not d.startswith(".")]
        rroot = nfc(os.path.relpath(root, VAULT))
        rroot = "" if rroot == "." else rroot.replace(os.sep, "/") + "/"
        dirs += [rroot + nfc(d) for d in dnames]
        files += [rroot + nfc(f) for f in fnames if not f.startswith(".")]
    return sorted(files), sorted(dirs)


def init():
    global FILES, DIRS, MD_FILES, TOP_ENTRIES, FILESET_LOWER
    FILES, DIRS = walk_vault()
    FILESET_LOWER = {f.lower() for f in FILES}
    MD_FILES = [f for f in FILES if f.lower().endswith(".md")]
    for f in FILES:
        BY_NAME[f.rsplit("/", 1)[-1].lower()].append(f)
    TOP_ENTRIES = {nfc(e) for e in os.listdir(VAULT) if not e.startswith(".")}
    for src in MD_FILES:
        LINKS[src] = extract_links(strip_code(read(os.path.join(VAULT, src))))


# ---------- 1. 断链 ----------

FENCE_RE = re.compile(r"^(\s*)(```+|~~~+)")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
WIKILINK_RE = re.compile(r"!?\[\[([^\[\]\n]*?)\]\]")
MDLINK_RE = re.compile(r"!?\[[^\]\n]*\]\(([^()\n]*(?:\([^()\n]*\)[^()\n]*)*)\)")
SCHEME_RE = re.compile(r"^[a-zA-Z][\w+.-]*:")


def strip_code(text):
    out, fence = [], None
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if fence:
            if m and m.group(2)[0] == fence[0] and len(m.group(2)) >= len(fence):
                fence = None
            out.append("")
            continue
        if m:
            fence = m.group(2)
            out.append("")
            continue
        out.append(INLINE_CODE_RE.sub("", line))
    return "\n".join(out)


def link_target(raw):
    t = raw.replace("\\|", "|").split("|", 1)[0].split("#", 1)[0].split("^", 1)[0]
    return nfc(t.strip().rstrip("\\").strip())


def md_target(raw):
    """Markdown 链接的目标；网址、锚点返回 None。"""
    t = raw.strip()
    if t.startswith("<"):
        t = t[1:].split(">", 1)[0]
    else:
        t = re.split(r"\s+[\"'(]", t, maxsplit=1)[0]  # 去掉 "标题"
    if not t or t.startswith(("#", "//")) or SCHEME_RE.match(t):
        return None
    t = t.split("#", 1)[0].split("?", 1)[0]
    return nfc(urllib.parse.unquote(t).strip())


def extract_links(text):
    out = [link_target(m.group(1)) for m in WIKILINK_RE.finditer(text)]
    for m in MDLINK_RE.finditer(text):
        t = md_target(m.group(1))
        if t:
            out.append(t)
    return out


def resolve(target, src):
    """返回解析到的库内路径，找不到返回 None。target 已去掉别名和标题。"""
    if not target:
        return src
    t = target.lstrip("/")
    srcdir = src.rsplit("/", 1)[0] + "/" if "/" in src else ""
    for c in (t, t + ".md"):
        cl = c.lower()
        if "/" not in c:
            hit = BY_NAME.get(cl)
            if hit:
                return hit[0]
            continue
        for p in (cl, (srcdir + c).lower(), os.path.normpath(srcdir + c).replace(os.sep, "/").lower()):
            if p in FILESET_LOWER:
                return p
        name = cl.rsplit("/", 1)[-1]
        for f in BY_NAME.get(name, []):
            if f.lower().endswith("/" + cl.lstrip("./")):
                return f
    return None


def check_broken():
    bad = []
    for src, links in LINKS.items():
        if is_noise(src):
            continue
        for target in links:
            if resolve(target, src) is None:
                bad.append((target, src))
    return bad


# ---------- 2. 规则里的路径 ----------

# 跑起来才生成的：新装的库里没有不算错
RUNTIME_PATHS = ("_系统/配置.toml", "_系统/缓存/", "_系统/数据/", "_系统/录音/文字稿/", "_系统/录音/音频/",
                 "_系统/待审/不再提.jsonl", "我的思考/我的思考 总览.md")
PLACEHOLDER_RE = re.compile(r"[<>*{}…]|\.\.\.|YYYY|MM|DD|HH|XXX|\$|某某|那一周|这一周|那一段")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")


def rule_files():
    out = [os.path.join(VAULT, f) for f in ROOT_RULES]
    for sub in ("_系统/规则", "_系统/工具/任务"):
        d = os.path.join(VAULT, sub)
        if os.path.isdir(d):
            out += sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".md"))
    return [p for p in out + skill_files() if os.path.isfile(p)]


def skill_files():
    out = []
    for sub in ("做法库", "_系统/技能"):
        d = os.path.join(VAULT, sub)
        if os.path.isdir(d):
            out += [os.path.join(d, s, "SKILL.md") for s in sorted(os.listdir(d))
                    if os.path.isfile(os.path.join(d, s, "SKILL.md"))]
    return out


def label(path):
    path = nfc(path).replace(os.sep, "/")
    v = nfc(VAULT).replace(os.sep, "/") + "/"
    return path[len(v):] if path.startswith(v) else path


def path_exists(p):
    if os.path.exists(p):
        return True
    # 文件系统里存的可能是 NFD 名字：逐级按 NFC、不分大小写比一遍
    p = os.path.abspath(p)
    drive, rest = os.path.splitdrive(p)
    cur = drive + os.sep
    for part in re.split(r"[/\\]", rest):
        if not part:
            continue
        try:
            names = {nfc(n).lower(): n for n in os.listdir(cur)}
        except OSError:
            return False
        hit = names.get(nfc(part).lower())
        if hit is None:
            return False
        cur = os.path.join(cur, hit)
    return True


def check_rule_paths():
    bad = []
    for rf in rule_files():
        rdir = os.path.dirname(rf)
        is_skill = rf.endswith("SKILL.md")
        seen = set()

        def to_full(tok):
            first = nfc(tok.split("/", 1)[0])
            if first in TOP_ENTRIES:
                return os.path.join(VAULT, tok)
            if is_skill and first and os.path.isdir(os.path.join(rdir, first)):
                return os.path.join(rdir, tok)
            return None

        def report(tok, lineno):
            if (tok.rstrip("/") + "/").startswith(tuple(r.rstrip("/") + "/" for r in RUNTIME_PATHS)):
                return
            if tok not in seen:
                seen.add(tok)
                bad.append("%s:%d `%s`" % (label(rf), lineno, tok))

        for lineno, line in enumerate(read(rf).split("\n"), 1):
            for m in BACKTICK_RE.finditer(line):
                content = m.group(1).strip()
                # 整段就是一个路径（文件名里可以有空格，如 `我的思考/我的思考 总览.md`）
                if "/" in content and not PLACEHOLDER_RE.search(content):
                    whole = re.sub(r":\d+$", "", content.strip("\"'"))
                    full = to_full(whole)
                    if full:
                        if path_exists(full.rstrip("/") or "/"):
                            continue
                        head = to_full(whole.split()[0])
                        if " " not in whole or not (head and path_exists(head.rstrip("/") or "/")):
                            report(whole, lineno)
                            continue
                # 否则当命令看：按空白拆开，逐个查像路径的
                for tok in content.split():
                    tok = re.sub(r":\d+$", "", tok.strip("\"'()（）,，。;；"))
                    if not tok or "/" not in tok or PLACEHOLDER_RE.search(tok):
                        continue
                    full = to_full(tok)
                    if full and not path_exists(full.rstrip("/") or "/"):
                        report(tok, lineno)
    return bad


# ---------- 3. 孤立页 ----------

def canvas_targets():
    out = set()
    for f in FILES:
        if not f.endswith(".canvas"):
            continue
        try:
            data = json.loads(read(os.path.join(VAULT, f)) or "{}")
        except ValueError:
            continue
        for node in data.get("nodes", []):
            if node.get("type") == "file" and node.get("file"):
                out.add(nfc(node["file"]).lower())
            for m in WIKILINK_RE.finditer(node.get("text", "") or ""):
                r = resolve(link_target(m.group(1)), f)
                if r:
                    out.add(r.lower())
    return out


def check_orphans():
    linked = canvas_targets()
    for src, links in LINKS.items():
        for target in links:
            r = resolve(target, src)
            if r and r.lower() != src.lower():
                linked.add(r.lower())
    counts = defaultdict(int)
    for f in MD_FILES:
        if "/" not in f or f.startswith(ORPHAN_EXEMPT) or ORPHAN_ENTRY_RE.search(f) or is_noise(f):
            continue
        if f.lower() not in linked:
            counts[f.split("/", 1)[0]] += 1
    return counts


# ---------- 4. 原话核对 ----------

QUOTE_CHARS = "「」『』“”‘’\"'"
WS_Q_RE = re.compile(r"[\s" + re.escape(QUOTE_CHARS) + r"]+")
TRANSCRIPT_PREFIX_RE = re.compile(r"^\s*(?:>\s*)?\[\d{1,2}:\d{2}(?::\d{2})?\]\s*[^：:\n]{0,20}[：:]", re.M)
SPEAKER_RE = re.compile(r"^([^：:，。？！、（\s]{1,12})(（[^）]{0,30}）)?[：:]")  # 「某某：」「某某（36:38）：」
NOTE_ONLY_RE = re.compile(r"^（[^）]*）$")  # 整段只是编者注，如「（另一处 01:16:26）」


def norm(s):
    return WS_Q_RE.sub("", s)


def norm_source(text):
    text = re.sub(r"^\s*>\s?", "", text, flags=re.M)
    return norm(TRANSCRIPT_PREFIX_RE.sub("", text))


def split_quote(q):
    q = q.strip()
    if q.startswith("「") and q.endswith("」"):
        q = q[1:-1]
    parts = []
    for seg in q.split("／"):
        seg = seg.strip()
        m = SPEAKER_RE.match(seg)
        if m:
            seg = seg[m.end():]
        for sub in re.split(r"……+|\.\.\.+", seg):
            n = norm(sub)
            if n and not NOTE_ONLY_RE.match(n):
                parts.append(n)
    return parts


def collect_quotes():
    """返回 [(问题页, 行号, 原话段列表, 出处链接目标列表)]"""
    out = []
    for f in MD_FILES:
        if not f.startswith("我的思考/") or f.count("/") < 2:
            continue
        lines = read(os.path.join(VAULT, f)).split("\n")
        for i, line in enumerate(lines):
            m = re.match(r"^\s*[-*] 原话[：:](.*)$", line)
            if not m:
                continue
            srcs = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("#") or re.match(r"^\s*[-*] 原话[：:]", nxt):
                    break
                if re.match(r"^\s*[-*] 出处[：:]", nxt):
                    srcs = [link_target(x) for x in re.findall(r"\[\[([^\]]+)\]\]", nxt)]
                    srcs += [t for t in (md_target(x) for x in re.findall(r"\]\(([^)]+)\)", nxt)) if t]
                    break
            out.append((f, i + 1, split_quote(m.group(1)), srcs))
    return out


def check_quotes():
    missing, no_src, no_note = [], [], []
    cache = {}
    quotes = collect_quotes()
    for f, ln, segs, srcs in quotes:
        where = "%s:%d" % (f, ln)
        if not srcs:
            no_src.append(where)
            continue
        bodies = []
        for src in srcs:
            note = resolve(src, f)
            if not note:
                no_note.append("%s → [[%s]]" % (where, src))
                continue
            if note not in cache:
                cache[note] = norm_source(read(os.path.join(VAULT, note)))
            bodies.append(cache[note])
        if not bodies:
            continue
        lost = [s for s in segs if not any(s in b for b in bodies)]
        if lost:
            missing.append("%s（出处 %s，%d/%d 段对不上，如「%s」）"
                           % (where, "；".join(srcs), len(lost), len(segs), lost[0][:20]))
    return quotes, missing, no_src, no_note


# ---------- 5. 最近 7 天没跑成的 ----------

def check_failed_runs():
    today = datetime.date.today()
    start = today - datetime.timedelta(days=6)
    out = []
    # 【没跑成】后面紧跟步骤名才算一条失败记录；后面是标点的只是提到这个词
    fail_re = re.compile(r"【没跑成】(?=[^\s，。、；：,.;:）)」]|$)")
    for line in read(os.path.join(VAULT, "_系统", "日志.md")).split("\n"):
        fm = fail_re.search(line)
        if not fm or fm.end() == len(line):
            continue
        m = re.match(r"^\s*-\s*(\d{4}-\d{2}-\d{2}(?: \d{1,2}:\d{2})?)", line)
        if not m:
            continue
        try:
            d = datetime.date.fromisoformat(m.group(1)[:10])
        except ValueError:
            continue
        if start <= d <= today:
            s = re.sub(r"^\s*-\s*", "", line)
            if fm.start() > len(m.group(0)) + 2:  # 失败夹在一行中间：从【没跑成】起取
                s = m.group(1) + " …" + line[fm.start():]
            out.append(s[:80])
    return out


# ---------- 6. 文件名不合规 ----------

NUMBERED_RE = re.compile(r"^\d{1,3}[-.、]")
BAD_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_RE = re.compile(r"^(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?$", re.I)
GOOD_DATE_RE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
BAD_DATE_RES = [
    re.compile(r"(?<!\d)\d{4}[./_年]\d{1,2}[./_月]\d{1,2}日?(?!\d)"),         # 2026.12.01、2026年12月1日
    re.compile(r"(?<!\d)\d{4}-(?:\d-\d{1,2}|\d{2}-\d)(?!\d)"),                 # 2026-12-1、2026-1-01
    re.compile(r"(?<!\d)20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"),  # 20261201
]
NAME_SKIP = ("_系统/缓存/",)
DATE_SKIP = ("_系统/", "个人资料/原件/", "做法库/")
DUP_OK = {"readme.md", "skill.md", "agents.md", "claude.md", "gemini.md"}


def date_problem(stem):
    for r in BAD_DATE_RES:
        if r.search(stem):
            return "日期不是 YYYY-MM-DD"
    m = GOOD_DATE_RE.search(stem)
    if m and m.start() > 0:
        return "日期不在开头"
    return ""


def check_names():
    dirset = set(DIRS)
    numbered, tilde, bad_chars, dates = [], [], [], []
    for p in DIRS + FILES:
        if p.startswith(NAME_SKIP) or EVALS_RE.match(p):
            continue
        is_dir = p in dirset
        name = p.rsplit("/", 1)[-1]
        stem = name if is_dir else os.path.splitext(name)[0]
        if NUMBERED_RE.match(stem):
            numbered.append(p)
        if "~" in name:
            tilde.append(p)
        if BAD_CHARS_RE.search(name) or name.endswith((" ", ".")) or RESERVED_RE.match(name):
            bad_chars.append(p)
        if (is_dir or name.lower().endswith((".md", ".canvas"))) and not p.startswith(DATE_SKIP):
            why = date_problem(stem)
            if why:
                dates.append("%s（%s）" % (p, why))
    dup = defaultdict(list)
    for f in MD_FILES:
        name = f.rsplit("/", 1)[-1].lower()
        if name in DUP_OK or f.startswith(("_系统/", "做法库/")):
            continue
        dup[name].append(f)

    def per_week(f):  # 规则规定每周都叫这个名字的
        return bool(re.match(r"^每周/[^/]+/周报\.md$", f))

    dups = ["%s：%s" % (k, "、".join(v)) for k, v in sorted(dup.items())
            if len(v) > 1 and any(not per_week(f) for f in v)]
    return numbered, tilde, bad_chars, dates, dups


def check_misplaced():
    repos, junk, big = [], [], []
    for root, dnames, fnames in os.walk(VAULT):
        rel = nfc(os.path.relpath(root, VAULT)).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        if rel and (".git" in dnames or ".git" in fnames):
            repos.append(rel.rstrip("/"))
        for d in dnames:
            if d in (".venv", "venv", "node_modules", "__pycache__"):
                junk.append(rel + d)
        dnames[:] = [d for d in dnames if not d.startswith(".") and d not in ("node_modules", "__pycache__", "venv")]
        if rel.startswith(("录音收件箱/", "_系统/录音/")):
            continue
        for f in fnames:
            try:
                size = os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
            if size > BIG_MB * 1024 * 1024:
                big.append((size, rel + nfc(f)))
    big.sort(reverse=True)
    return sorted(repos), sorted(junk), big


# ---------- 7. 规则太长 ----------

def check_rule_size():
    targets = [os.path.join(VAULT, f) for f in ("AGENTS.md", "我的规则.md")]
    d = os.path.join(VAULT, "_系统", "规则")
    if os.path.isdir(d):
        targets += sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".md"))
    targets += skill_files()
    rows = [(label(p), len(read(p).splitlines())) for p in targets if os.path.isfile(p)]
    return rows, [r for r in rows if r[1] > RULE_MAX_LINES]


# ---------- 输出 ----------

def section(title, fn):
    try:
        return fn()
    except Exception as e:  # 单项出错不影响别的项
        return ["%s：检查出错（%s: %s）" % (title, type(e).__name__, e)]


def r_broken():
    bad = check_broken()
    groups = defaultdict(list)  # 同一个不存在的目标合成一行
    counts = defaultdict(int)
    for target, src in bad:
        counts[target] += 1
        if src not in groups[target]:
            groups[target].append(src)
    rows = []
    for target, srcs in sorted(groups.items(), key=lambda kv: (-counts[kv[0]], kv[0])):
        more = "等 %d 篇" % len(srcs) if len(srcs) > 2 else ""
        rows.append("[[%s]] ×%d：%s%s" % (target, counts[target], "、".join(srcs[:2]), more))
    return ["1. 断链：%d 处（指向 %d 个不存在的目标）" % (len(bad), len(groups))] + show(rows)


def r_rule_paths():
    bad = check_rule_paths()
    return ["2. 规则里指向不存在的路径：%d 处" % len(bad)] + show(bad)


def r_orphans():
    c = check_orphans()
    detail = "，".join("%s %d" % (k, v) for k, v in sorted(c.items(), key=lambda x: -x[1]))
    return ["3. 孤立页：%d 篇" % sum(c.values()) + ("（%s）" % detail if detail else "")]


def r_quotes():
    quotes, missing, no_src, no_note = check_quotes()
    out = ["4. 原话在出处里找不到：%d 处（共 %d 条原话）" % (len(missing), len(quotes))]
    out += show(missing)
    if no_src:
        out.append("   原话下面没有出处链接：%d 处" % len(no_src))
        out += show(no_src)
    if no_note:
        out.append("   出处笔记不存在：%d 处" % len(no_note))
        out += show(no_note)
    return out


def r_failed():
    rows = check_failed_runs()
    return ["5. 最近 7 天没跑成的：%d 处" % len(rows)] + show(rows)


def r_names():
    numbered, tilde, bad_chars, dates, dups = check_names()
    repos, junk, big = check_misplaced()
    out = ["6. 文件名不合规和不该放进库的："]
    for title, rows in (("名字以数字编号开头", numbered), ("名字里带 ~", tilde),
                        ("名字里有 Windows 不允许的字符、以空格或点结尾、是保留名", bad_chars),
                        ("日期写法不对", dates), ("重名的 .md", dups),
                        ("代码仓库（带 .git 的文件夹）", repos), (".venv / node_modules / __pycache__", junk)):
        out.append(" %s：%d 处" % (title, len(rows)))
        out += show(rows)
    out.append(" 超过 %dMB 的文件：%d 个，共 %.0f MB" % (BIG_MB, len(big), sum(s for s, _ in big) / 1024 / 1024))
    out += show("%s（%.0f MB）" % (f, s / 1024 / 1024) for s, f in big)
    return out


def r_size():
    rows, over = check_rule_size()
    out = ["7. 规则太长：查了 %d 份，超过 %d 行的 %d 份" % (len(rows), RULE_MAX_LINES, len(over))]
    out += show("%s：%d 行" % r for r in over)
    return out


def main():
    print("# 库体检 %s\n" % datetime.date.today().isoformat())
    if not os.path.isdir(VAULT):
        print("库不存在：%s" % VAULT)
        return
    init()
    for title, fn in (("1. 断链", r_broken), ("2. 规则里的路径", r_rule_paths), ("3. 孤立页", r_orphans),
                      ("4. 原话核对", r_quotes), ("5. 没跑成的", r_failed), ("6. 文件名", r_names),
                      ("7. 规则太长", r_size)):
        print("\n".join(section(title, fn)))
        print()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("库体检出错：%s: %s" % (type(e).__name__, e))
    sys.exit(0)
