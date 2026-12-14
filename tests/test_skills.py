"""可选功能技能（vault/_系统/技能/*/scripts/）的单元测试。

每个测试用一个临时目录当知识库（从 vault/ 复制），不碰本机真实的库；不联网、不装第三方库。
运行：python3 -m unittest tests.test_skills（在仓库根目录）
"""
from __future__ import annotations

import array
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True  # 不在 vault/ 的技能文件夹里留 __pycache__
REPO = Path(__file__).resolve().parents[1]
SKILLS = REPO / "vault/_系统/技能"
FIX = REPO / "tests/fixtures/skills"
HAS_GIT = shutil.which("git") is not None
MINE = ["clip", "doc-to-md", "image-ingest", "search", "highlights", "morning-brief", "write", "career", "media-transcribe",
        "course-review", "capture", "journal", "privacy", "decide", "people", "daily", "teach"]


def load(rel: str):
    """按路径加载技能脚本（路径里有中文和连字符，不能直接 import）。"""
    path = SKILLS / rel
    name = "skill_" + rel.replace("/", "_").replace("-", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ret = fn(*a, **kw)
    return ret, buf.getvalue()


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = self.tmp / "库"
        shutil.copytree(REPO / "vault", self.vault, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        self.old_env = os.environ.get("VAULT")
        os.environ["VAULT"] = str(self.vault)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.restore_env)

    def restore_env(self):
        if self.old_env is None:
            os.environ.pop("VAULT", None)
        else:
            os.environ["VAULT"] = self.old_env

    def write(self, rel: str, text: str) -> Path:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


# ---------- highlights ----------

class TestHighlights(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("highlights/scripts/highlights.py")

    def test_kindle_zh_dedupe_and_note(self):
        books = self.m.parse_kindle((FIX / "kindle_zh.txt").read_text(encoding="utf-8-sig"))
        by = {b.title: b for b in books}
        b = by["置身事内：中国政府与经济发展"]
        self.assertEqual(b.author, "兰小欢")
        texts = [c.text for c in b.clips]
        self.assertEqual(len(b.clips), 2, texts)  # 改过的旧划线去掉，书签不算
        self.assertIn("也是推动者", texts[0])
        self.assertEqual(b.clips[0].note, "这和我在宏观课上学的不太一样")
        self.assertEqual(b.clips[0].date, "2026-03-04")
        self.assertEqual(b.clips[1].page, "15")
        self.assertEqual(len(by["少即是多【为何生活富足的日本人并不觉得自己幸福】"].clips), 1)

    def test_kindle_en(self):
        b = self.m.parse_kindle((FIX / "kindle_en.txt").read_text(encoding="utf-8"))[0]
        self.assertEqual(b.author, "Hunt, Andrew;Thomas, David")
        self.assertEqual([c.text for c in b.clips], ["Care about your craft.", "Don't live with broken windows."])
        self.assertEqual(b.clips[0].note, "Applies to notes too.")
        self.assertEqual(b.clips[0].date, "2024-03-04")
        self.assertEqual(b.clips[1].date, "2024-03-05")

    def test_import_is_idempotent_and_keeps_user_text(self):
        src = str(FIX / "kindle_zh.txt")
        code, out = quiet(self.m.main, ["kindle", src, "--date", "2026-12-11"])
        self.assertEqual(code, 0)
        page = self.vault / "阅读/《置身事内》读书笔记.md"
        self.assertTrue(page.exists(), out)
        text = page.read_text(encoding="utf-8")
        self.assertIn("书名: 置身事内：中国政府与经济发展", text)
        self.assertEqual(self.m.yaml_str("Clean Code: A Handbook"), '"Clean Code: A Handbook"')  # 半角冒号加引号
        self.assertIn("**我的批注**：这和我在宏观课上学的不太一样", text)
        page.write_text(text.replace("（这一节是你自己的，AI 不改。）", "这本书讲地方政府。"), encoding="utf-8")
        _, out2 = quiet(self.m.main, ["kindle", src, "--date", "2026-12-12"])
        self.assertIn("共新加 0 条划线", out2)
        self.assertIn("这本书讲地方政府。", page.read_text(encoding="utf-8"))
        self.assertTrue((self.vault / "阅读/《少即是多》读书笔记.md").exists())

    def test_new_clips_go_to_end_of_section(self):
        b = self.m.Book("测试书", "某人", "Kindle", [self.m.Clip("测试书", text="第一条", order=1)])
        self.m.import_books([b], self.vault / "阅读", "2026-12-01")
        page = self.vault / "阅读/《测试书》读书笔记.md"
        page.write_text(page.read_text(encoding="utf-8") + "\n## 我后来加的一节\n\n内容\n", encoding="utf-8")
        b.clips.append(self.m.Clip("测试书", text="第二条", order=2))
        res = self.m.import_books([b], self.vault / "阅读", "2026-12-02")
        self.assertEqual(len(res[0][1]), 1)
        text = page.read_text(encoding="utf-8")
        self.assertLess(text.index("第二条"), text.index("## 我后来加的一节"))
        self.assertIn("更新: 2026-12-02", text)

    def test_weread(self):
        books = self.m.parse_weread((FIX / "weread.txt").read_text(encoding="utf-8"))
        self.assertEqual(len(books), 1)
        b = books[0]
        self.assertEqual((b.title, b.author), ("置身事内", "兰小欢"))
        self.assertEqual(len(b.clips), 3)
        self.assertEqual(b.clips[1].text, "政府和市场的边界\n不是固定的。")
        self.assertEqual(b.clips[2].note, "这里的分税制讲得最清楚")
        self.assertEqual(b.clips[2].chapter, "第二章 财税与政府行为")
        self.assertEqual(b.clips[2].date, "2026-03-05")
        page = self.m.merge(self.m.new_page(b, "2026-12-11"), b.clips, "2026-12-11")[0]
        self.assertIn("### 第一章 地方政府的权力与事务", page)
        self.assertIn("### 第二章 财税与政府行为", page)

    def test_unrecognized_file(self):
        p = self.write("乱的.txt", "随便写的一段话\n")
        code, out = quiet(self.m.main, ["weread", str(p)])
        self.assertEqual(code, 2)
        self.assertIn("一条划线都没认出来", out)

    def test_short_title(self):
        self.assertEqual(self.m.short_title("少即是多【副标题】"), "少即是多")
        self.assertEqual(self.m.short_title("置身事内：中国政府与经济发展"), "置身事内")
        self.assertEqual(self.m.short_title("A/B 测试?"), "A_B 测试_")


# ---------- course-review ----------

class TestReview(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("course-review/scripts/review.py")
        self.course = self.vault / "课程/线性代数"

    def test_sm2(self):
        self.assertEqual(self.m.sm2(5, 0, 0, 2.5), (1, 1, 2.6))
        self.assertEqual(self.m.sm2(4, 1, 1, 2.6), (2, 6, 2.6))
        reps, interval, ef = self.m.sm2(3, 2, 6, 2.6)
        self.assertEqual((reps, interval), (3, 16))
        self.assertAlmostEqual(ef, 2.46)
        self.assertEqual(self.m.sm2(1, 3, 16, 2.46), (0, 1, 2.46))
        self.assertEqual(self.m.sm2(0, 0, 0, 1.3)[2], 1.3)
        with self.assertRaises(ValueError):
            self.m.sm2(6, 0, 0, 2.5)

    def test_add_grade_due(self):
        t = self.m.cmd_init(self.course, None)
        d0 = dt.date(2026, 12, 11)
        self.assertTrue(self.m.cmd_add(t, "特征值的定义", "第五章", "[[讲义：特征值|特征值]]", d0))
        self.assertFalse(self.m.cmd_add(t, "特征值的定义", "", "", d0))
        self.m.cmd_add(t, "行列式", "第二章", "", d0)
        due = self.m.cmd_due([t], d0)
        self.assertEqual({d["知识点"] for d in due}, {"特征值的定义", "行列式"})
        r = self.m.cmd_grade(t, "特征值的定义", 5, d0)
        self.assertEqual((r["下次复习"], r["掌握度"]), ("2026-12-12", "会"))
        r = self.m.cmd_grade(t, "特征值的定义", 5, dt.date(2026, 12, 12))
        self.assertEqual((r["下次复习"], r["掌握度"]), ("2026-12-18", "熟"))
        r = self.m.cmd_grade(t, "行列式", 1, d0)
        self.assertEqual(r["掌握度"], "生")
        due = self.m.cmd_due(self.m.trackers([], self.vault), dt.date(2026, 12, 12))
        self.assertEqual([d["知识点"] for d in due], ["行列式"])
        self.assertEqual(len(self.m.cmd_due([t], dt.date(2026, 12, 12), days=7)), 2)
        text = t.read_text(encoding="utf-8")
        self.assertIn("[[讲义：特征值\\|特征值]]", text)  # 表格里的竖线转义了，重写多次不坏
        self.assertEqual(len(self.m.Tracker(t).rows), 2)

    def test_exam_caps_interval(self):
        t = self.m.cmd_init(self.course, "2026-12-20")
        d0 = dt.date(2026, 12, 1)
        self.m.cmd_add(t, "秩", "第三章", "", d0)
        for day in (1, 2):
            self.m.cmd_grade(t, "秩", 5, dt.date(2026, 12, day))
        r = self.m.cmd_grade(t, "秩", 5, dt.date(2026, 12, 8))  # 本来要隔 16 天左右
        self.assertEqual(r["下次复习"], "2026-12-19")

    def test_plan_covers_everything(self):
        t = self.m.cmd_init(self.course, "2026-12-15")
        d0 = dt.date(2026, 12, 11)
        for name in ("甲", "乙", "丙", "丁"):
            self.m.cmd_add(t, name, "", "", d0)
        self.m.cmd_grade(t, "甲", 1, d0)
        plan = self.m.cmd_plan(t, d0, None)
        self.assertEqual(plan.count("## 2026-12-"), 4)
        for name in ("甲", "乙", "丙", "丁"):
            self.assertIn(f"- [ ] {name}", plan)
        self.assertGreaterEqual(plan.count("- [ ] 甲"), 3)  # 生的排三遍

    def test_anki(self):
        q = self.course / "复习题/2026-12-11 复习题：第五章.md"
        q.parent.mkdir(parents=True)
        q.write_text("# 复习题\n\n## 题 1 · 知识点：特征值的定义\n什么是特征值？\n\n> [!答案]-\n> Ax = λx 的 λ\n> 且 x 非零\n\n作答：我不知道\n\n"
                     "## 题 2 · 知识点：秩\n没有答案的题不导出\n", encoding="utf-8")
        out = self.tmp / "a.csv"
        self.assertEqual(self.m.cmd_anki([q], out), 1)
        lines = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "#separator:Comma")
        self.assertIn("什么是特征值？", lines[3])
        self.assertIn("线性代数 第五章 特征值的定义", lines[-1])
        self.assertNotIn("我不知道", out.read_text(encoding="utf-8"))


# ---------- privacy ----------

def make_id(prefix17: str) -> str:
    w = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    return prefix17 + "10X98765432"[sum(int(a) * b for a, b in zip(prefix17, w)) % 11]


def make_card(prefix: str) -> str:
    for d in "0123456789":
        s = prefix + d
        total = 0
        for i, ch in enumerate(reversed(s)):
            n = int(ch) * (2 if i % 2 else 1)
            total += n - 9 if n > 9 else n
        if total % 10 == 0:
            return s
    raise AssertionError


class TestPrivacy(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("privacy/scripts/scan.py")
        self.ign = load("privacy/scripts/ai_ignore.py")

    def test_checks(self):
        good = make_id("11010519491231002")
        self.assertTrue(self.m.id_ok(good))
        self.assertFalse(self.m.id_ok(good[:-1] + ("0" if good[-1] != "0" else "1")))
        self.assertFalse(self.m.id_ok("110105194913310021"))  # 13 月
        self.assertTrue(self.m.luhn_ok("4111111111111111"))
        self.assertFalse(self.m.luhn_ok("4111111111111112"))

    def test_scan_line(self):
        idn, card = make_id("11010519491231002"), make_card("622202100112345678")
        line = f"身份证 {idn}，卡号 {card}，手机 138-1234-5678，邮箱 zhang.san@pku.edu.cn"
        hits = dict(self.m.scan_line(line, set(self.m.TYPES)))
        self.assertEqual(hits["身份证"], idn[:6] + "********" + idn[-4:])
        self.assertEqual(hits["银行卡"], card[:4] + " **** **** " + card[-4:])
        self.assertEqual(hits["手机号"], "138****5678")
        self.assertEqual(hits["邮箱"], "z***@pku.edu.cn")
        self.assertEqual(self.m.scan_line("家住海淀区中关村大街 27 号 3 栋 2 单元 501 室", {"住址"})[0][0], "住址")
        self.assertEqual(self.m.scan_line(f"订单 {idn}0", {"身份证"}), [])  # 更长的数字串里不算
        self.assertEqual(self.m.scan_line("会议号 12345678901234567", set(self.m.TYPES)), [])

    def test_scan_skips_ai_ignore_and_cache(self):
        self.write("每周/a.md", "电话 13912345678\n")
        self.write("个人资料/原件/证.md", f"{make_id('11010519491231002')}\n")
        self.write("_系统/缓存/x.md", "13912345678\n")
        hits = self.m.scan(self.vault)
        self.assertEqual({h["文件"] for h in hits}, {"每周/a.md", "个人资料/原件/证.md"})
        self.assertEqual(hits[[h["文件"] for h in hits].index("每周/a.md")]["行"], 1)
        quiet(self.ign.main, ["add", "个人资料/原件"])
        self.assertEqual({h["文件"] for h in self.m.scan(self.vault)}, {"每周/a.md"})
        self.assertEqual(len(self.m.scan(self.vault, include_ignored=True)), 2)

    def test_ai_ignore_add_remove(self):
        _, out = quiet(self.ign.main, ["add", "个人资料/原件/", "--dry-run"])
        self.assertIn("会改", out)
        self.assertFalse((self.vault / ".cursorignore").exists())
        quiet(self.ign.main, ["add", "个人资料/原件"])
        quiet(self.ign.main, ["add", "个人资料/原件"])  # 重复加不重复写
        rules = (self.vault / "我的规则.md").read_text(encoding="utf-8")
        self.assertEqual(rules.count("- `个人资料/原件/`"), 1)
        self.assertIn("## 我的要求", rules)
        self.assertEqual(self.ign.rules_list(rules), ["个人资料/原件"])
        self.assertEqual((self.vault / ".cursorignore").read_text(encoding="utf-8"), "个人资料/原件/\n")
        claude = json.loads((self.vault / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertEqual(claude["permissions"]["deny"], ["Read(./个人资料/原件/**)"])
        quiet(self.ign.main, ["remove", "个人资料/原件"])
        self.assertEqual(self.ign.rules_list((self.vault / "我的规则.md").read_text(encoding="utf-8")), [])
        self.assertNotIn("个人资料", (self.vault / ".geminiignore").read_text(encoding="utf-8"))
        with self.assertRaises(SystemExit):
            self.ign.norm("../外面")


# ---------- decide ----------

DECISION = """---
类型: 决策
决定: 暑假去实习还是做科研
定下: 2026-12-01
信心: 60%
下次回看: {d}
状态: {s}
---
# 暑假去实习还是做科研
"""


class TestDecide(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("decide/scripts/due.py")

    def test_due_and_queue(self):
        self.write("我的思考/决策/2026-12-01 决定：暑假.md", DECISION.format(d="2026-12-10", s="待回看"))
        self.write("我的思考/决策/2026-12-02 决定：以后.md", DECISION.format(d="2027-05-01", s="待回看"))
        self.write("我的思考/决策/2026-11-01 决定：结束了.md", DECISION.format(d="2026-11-20", s="已结束"))
        today = dt.date(2026, 12, 11)
        items = self.m.due(self.vault, today)
        self.assertEqual([i["页"] for i in items], ["2026-12-01 决定：暑假"])
        self.assertEqual(items[0]["过期天数"], 1)
        self.assertEqual(self.m.to_queue(self.vault, items, today), 1)
        self.assertEqual(self.m.to_queue(self.vault, items, today), 0)
        q = (self.vault / "_系统/待审/待审清单.md").read_text(encoding="utf-8")
        sec = q.split("## 要问你的")[1].split("## 打算删的")[0]
        self.assertIn("- [ ] 该回看这个决定了：暑假去实习还是做科研（2026-12-01 定的，当时信心 60%）", sec)
        self.assertIn("  - 哪天：2026-12-11", sec)
        self.assertIn("| 话题候选 |", q)  # 开头的条数表没动


# ---------- morning-brief ----------

class TestBrief(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("morning-brief/scripts/brief.py")

    def test_build_and_keep_state(self):
        today = dt.date(2026, 12, 11)
        todo = (self.vault / "每周/待办清单.md").read_text(encoding="utf-8")
        todo = todo.replace("## 短期 · 只能你做的\n", "## 短期 · 只能你做的\n\n- [ ] 交线代作业 2026-12-11\n- [ ] 还书 2026-12-09\n"
                            "- [ ] 回张老师邮件【紧急】\n- [ ] 以后的事 2026-12-30\n- [x] 做完的 2026-12-01\n")
        self.write("每周/待办清单.md", todo)
        q = (self.vault / "_系统/待审/待审清单.md").read_text(encoding="utf-8")
        q = q.replace("## 知识候选\n", "## 知识候选\n\n- [ ] SSH 用密钥登录\n  - 哪天：2026-12-10\n").replace("## 过期\n", "## 过期\n\n- [ ] 旧的\n")
        self.write("_系统/待审/待审清单.md", q)
        rv = load("course-review/scripts/review.py")
        t = rv.cmd_init(self.vault / "课程/线代", None)
        rv.cmd_add(t, "特征值", "", "", today)
        self.write("我的思考/决策/2026-12-01 决定：暑假.md", DECISION.format(d="2026-12-11", s="待回看"))
        self.write("_系统/日志.md", "# 日志\n\n- 2026-12-11 00:40 【没跑成】随记：超时\n- 2026-12-11 00:50 【每日整理】完成到 2026-12-10。\n")
        yesterday = self.m.brief_path(self.vault, today - dt.timedelta(days=1))
        self.write(yesterday.relative_to(self.vault).as_posix(), "## 到期的待办\n\n- [ ] 还书（过期 1 天）\n\n## 我今天还要做\n\n- [ ] 买电池\n- [x] 跑步\n")
        text = self.m.build(self.vault, today)
        self.assertIn("- [ ] 交线代作业 2026-12-11（今天到期）", text)
        self.assertIn("- [ ] 还书 2026-12-09（过期 2 天）", text)
        self.assertIn("- [ ] 回张老师邮件【紧急】", text)
        self.assertNotIn("以后的事", text)
        self.assertIn("线代｜特征值", text)
        self.assertIn("[[2026-12-01 决定：暑假]]", text)
        self.assertIn("- [ ] 买电池", text.split("## 昨天没做完的")[1])
        self.assertNotIn("跑步", text)
        self.assertIn("还有 1 条没定：知识候选 1", text)
        self.assertIn("1 处【没跑成】", text)
        _, out = quiet(self.m.main, ["--date", "2026-12-11"])
        path = self.m.brief_path(self.vault, today)
        self.assertTrue(path.exists(), out)
        self.assertEqual(path.parent.name, "2026-12-07_12-13")
        saved = path.read_text(encoding="utf-8").replace("- [ ] 回张老师邮件【紧急】", "- [x] 回张老师邮件【紧急】")
        saved = saved.replace("## 我今天还要做\n\n- [ ] ", "## 我今天还要做\n\n- [ ] 去取快递")
        path.write_text(saved, encoding="utf-8")
        quiet(self.m.main, ["--date", "2026-12-11"])
        again = path.read_text(encoding="utf-8")
        self.assertIn("- [x] 回张老师邮件【紧急】", again)
        self.assertIn("- [ ] 去取快递", again)

    def test_empty_vault(self):
        text = self.m.build(self.vault, dt.date(2026, 12, 11))
        self.assertIn("今天没有到期的。", text)
        self.assertIn("没有等你定的。", text)


# ---------- clip ----------

class TestReadLater(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("clip/scripts/readlater.py")

    def test_queue_flow(self):
        self.assertTrue(self.m.add(self.vault, "https://mp.weixin.qq.com/s/abc?scene=1&from=timeline", "讲 RAG"))
        self.assertFalse(self.m.add(self.vault, "https://mp.weixin.qq.com/s/abc", ""))  # 去掉分享参数后是同一篇
        self.m.add(self.vault, "https://en.wikipedia.org/wiki/Foo_(bar)", "")
        self.write("阅读/2026-12-10 旧文.md", "---\n链接: https://example.com/old/\n---\n")
        p = self.vault / "阅读/稍后读.md"
        p.write_text(p.read_text(encoding="utf-8").replace("## 已处理", "【B站】有意思的视频 https://www.example.com/old?utm_source=x）\n\n## 已处理"),
                     encoding="utf-8")
        items = self.m.pending(self.vault)
        self.assertEqual([i["链接"] for i in items], ["https://mp.weixin.qq.com/s/abc?scene=1&from=timeline",
                                                     "https://en.wikipedia.org/wiki/Foo_(bar)", "https://www.example.com/old?utm_source=x"])
        self.assertEqual(items[0]["随链接的文字"], "讲 RAG")
        self.assertEqual(items[2]["已有摘要"], "2026-12-10 旧文")
        self.assertEqual(self.m.fail(self.vault, "https://en.wikipedia.org/wiki/Foo_(bar)", "403", "2026-12-11"), 1)
        self.assertEqual(self.m.fail(self.vault, "https://en.wikipedia.org/wiki/Foo_(bar)", "超时", "2026-12-12"), 2)
        self.assertEqual(self.m.pending(self.vault)[1]["失败次数"], 2)
        self.assertTrue(self.m.done(self.vault, "https://mp.weixin.qq.com/s/abc", "2026-12-11 RAG 综述", "2026-12-11"))
        text = p.read_text(encoding="utf-8")
        done_part = text.split("## 已处理")[1]
        self.assertIn("- 2026-12-11 https://mp.weixin.qq.com/s/abc?scene=1&from=timeline 讲 RAG → [[2026-12-11 RAG 综述]]", done_part)
        self.assertNotIn("mp.weixin", text.split("## 已处理")[0])
        self.assertFalse(self.m.done(self.vault, "https://nope.example.com", "", "2026-12-11"))


# ---------- search ----------

class TestSearch(VaultCase):
    def setUp(self):
        super().setUp()
        self.m = load("search/scripts/search.py")
        self.write("每周/2026-12-08_12-14/2026-12-09 录音：组会.md", "# 组会\n讨论了大模型评测。\n张老师说评测要看真实任务。\n")
        self.write("我的思考/职业/读研还是工作.md", "# 读研还是工作\n我觉得评测方向值得读研。\n")
        self.write("阅读/2026-12-01 大模型.md", "# 大模型综述\n只讲大模型训练。\n")
        self.write(".obsidian/x.md", "大模型 评测\n")
        self.write("个人资料/原件/秘密.md", "大模型 评测\n")
        rules = self.vault / "我的规则.md"
        rules.write_text(rules.read_text(encoding="utf-8") + "\n## AI 不读\n\n- `个人资料/原件/`\n", encoding="utf-8")

    def test_and_any_name(self):
        hits = self.m.search(self.vault, ["大模型", "评测"])
        self.assertEqual([h["文件"] for h in hits], ["每周/2026-12-08_12-14/2026-12-09 录音：组会.md"])
        self.assertEqual(hits[0]["行"][0][0], 2)
        files = {h["文件"] for h in self.m.search(self.vault, ["大模型", "评测"], any_term=True)}
        self.assertEqual(len(files), 3)
        self.assertFalse(any(f.startswith((".obsidian", "个人资料/原件")) for f in files))
        self.assertEqual(self.m.search(self.vault, ["读研"], name_only=True)[0]["链接"], "[[读研还是工作]]")
        self.assertEqual({h["文件"] for h in self.m.search(self.vault, ["评测"], within=["我的思考"])}, {"我的思考/职业/读研还是工作.md"})
        self.assertEqual(self.m.search(self.vault, ["铁律"]), [])  # 默认不搜规则文件
        self.assertIn("AGENTS.md", {h["文件"] for h in self.m.search(self.vault, ["铁律"], system=True)})

    def test_semantic_with_fake_embedder(self):
        sem = load("search/scripts/semantic.py")
        calls = []

        def fake(texts, model):  # 按几个关键字出向量，代替 Ollama
            calls.append(len(texts))
            keys = ["评测", "读研", "训练", "组会"]
            return [[float(t.count(k)) + 0.01 for k in keys] for t in texts]

        idx = sem.Index(self.vault, "fake", embed=fake, db=self.tmp / "idx.sqlite")
        self.addCleanup(idx.db.close)
        files, chunks = idx.update()
        self.assertGreater(files, 0)
        self.assertGreater(chunks, 0)
        top = idx.query("训练", k=3)
        self.assertEqual(top[0]["文件"], "阅读/2026-12-01 大模型.md")
        self.assertFalse(any(r["文件"].startswith("个人资料/原件") for r in idx.query("评测", k=20)))  # AI 不读的地方不进索引
        calls.clear()
        self.assertEqual(idx.update(), (0, 0))  # 没改过的不重算
        self.write("阅读/2026-12-01 大模型.md", "# 大模型综述\n只讲大模型训练。\n\n## 新加\n读研的人也要懂训练。\n")
        f2, c2 = idx.update()
        self.assertEqual(f2, 1)
        self.assertEqual(c2, 1)  # 只算新段落
        (self.vault / "阅读/2026-12-01 大模型.md").unlink()
        idx.update()
        self.assertFalse(any(r["文件"].startswith("阅读") for r in idx.query("训练", k=20)))

    def test_chunks(self):
        sem = load("search/scripts/semantic.py")
        parts = sem.chunks("---\n类型: x\n---\n# 标题\n\n第一段\n\n## 小节\n\n" + "长" * 1500, "文件")
        self.assertEqual(parts[0], ("文件 › 标题", "第一段"))
        self.assertTrue(all(len(t) <= 1200 for _, t in parts))
        self.assertTrue(parts[-1][0].endswith("小节"))


# ---------- people ----------

class TestPeople(VaultCase):
    def test_counts(self):
        m = load("people/scripts/mentions.py")
        table = self.vault / "人物/名字表.md"
        table.write_text(table.read_text(encoding="utf-8") + "| 张伟 | 章伟、张维 | 组会的老师 |\n| 李华 | | 同学 |\n", encoding="utf-8")
        for i, (who) in enumerate(["张伟", "章伟", "张伟", "李华"]):
            self.write(f"每周/2026-12-08_12-14/2026-12-0{i + 1} 录音：会{i}.md", f"今天{who}说了话。\n{who}又说。\n")
        self.write("我的思考/x.md", "张伟\n")  # 不在统计范围
        people = m.name_table(self.vault)
        self.assertEqual(people[0]["别写法"], ["章伟", "张维"])
        res = {r["名字"]: r for r in m.count(self.vault, people)}
        self.assertEqual(res["张伟"]["篇数"], 3)
        self.assertTrue(res["张伟"]["该建卡"])
        self.assertFalse(res["李华"]["该建卡"])
        self.write("人物/张伟.md", "# 张伟\n")
        self.assertFalse({r["名字"]: r for r in m.count(self.vault, people)}["张伟"]["该建卡"])
        self.assertEqual(len(m.lines_for(self.vault, people[0])), 6)


# ---------- daily undo ----------

@unittest.skipUnless(HAS_GIT, "没装 git")
class TestUndo(VaultCase):
    def snap(self, msg):
        subprocess.run([sys.executable, str(self.vault / "_系统/工具/快照.py"), msg], cwd=self.vault, capture_output=True,
                       env={**os.environ, "VAULT": str(self.vault)}, check=True)

    def test_plan_and_apply(self):
        cfg = (self.vault / "_系统/配置.模板.toml").read_text(encoding="utf-8")
        self.write("_系统/配置.toml", cfg.replace('dir = ""', f"dir = {json.dumps(str(self.tmp / 'history.git'))}"))
        m = load("daily/scripts/undo.py")
        self.write("每周/a.md", "原来的 a\n")
        self.write("每周/b.md", "原来的 b\n")
        self.write("d.md", "原来的 d\n")
        self.snap("每日整理后")              # 上一次整理
        self.snap("每日整理前")              # 没改动，不会新建提交
        self.write("每周/a.md", "整理改过的 a\n")
        self.snap("任务前：分拣")
        self.write("每周/新笔记.md", "整理新建的\n")
        self.write("每周/后来又改.md", "整理新建的\n")
        (self.vault / "每周/b.md").unlink()
        (self.vault / "阅读").mkdir(exist_ok=True)
        (self.vault / "d.md").rename(self.vault / "阅读/d.md")
        with open(self.vault / "_系统/日志.md", "a", encoding="utf-8") as f:
            f.write(f"- {dt.datetime.now():%Y-%m-%d %H:%M} 分拣：x.pdf → 课程/\n")
        self.snap("每日整理后")
        self.write("每周/后来又改.md", "他后来改的\n")

        runs = m.runs(self.vault)
        self.assertEqual(len(runs), 1)
        p = m.plan(self.vault, runs[0]["base"], runs[0]["head"])
        st = {c["新"]: (c["状态"], c["之后又改过"]) for c in p["改动"]}
        self.assertEqual(st["每周/a.md"], ("M", False))
        self.assertEqual(st["每周/b.md"], ("D", False))
        self.assertEqual(st["阅读/d.md"][0], "R")
        self.assertEqual(st["每周/新笔记.md"], ("A", False))
        self.assertEqual(st["每周/后来又改.md"], ("A", True))
        self.assertNotIn("_系统/日志.md", st)
        self.assertTrue(any("x.pdf" in x for x in p["挪动记录"]))

        done = m.apply(self.vault, p, False, dt.date(2026, 12, 11))
        self.assertEqual(done["跳过"], 1)
        self.assertEqual((self.vault / "每周/a.md").read_text(encoding="utf-8"), "原来的 a\n")
        self.assertEqual((self.vault / "每周/b.md").read_text(encoding="utf-8"), "原来的 b\n")
        self.assertEqual((self.vault / "d.md").read_text(encoding="utf-8"), "原来的 d\n")
        self.assertFalse((self.vault / "阅读/d.md").exists())
        self.assertFalse((self.vault / "每周/新笔记.md").exists())
        moved = list((self.vault / "_系统/待审/打算删的").rglob("新笔记.md"))
        self.assertEqual(len(moved), 1)
        self.assertEqual((self.vault / "每周/后来又改.md").read_text(encoding="utf-8"), "他后来改的\n")
        q = (self.vault / "_系统/待审/待审清单.md").read_text(encoding="utf-8")
        self.assertIn("撤销每日整理时挪出来的 1 个新文件", q.split("## 打算删的")[1].split("## 过期")[0])
        self.assertIn("撤销每日整理", (self.vault / "_系统/日志.md").read_text(encoding="utf-8"))


# ---------- 其他小函数 ----------

class TestSmallParts(VaultCase):
    def test_ocr_order_lines(self):
        m = load("image-ingest/scripts/ocr.py")
        box = lambda x, y, w=100, h=20: [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
        items = [(box(300, 52), "张老师", 0.9), (box(10, 10), "第五章", 0.99), (box(10, 50), "作业：周三前交", 0.95),
                 (box(10, 90), "模糊的字", 0.3)]
        self.assertEqual(m.order_lines(items), ["第五章", "作业：周三前交  张老师", "模糊的字（?）"])
        self.assertEqual(m.order_lines([]), [])

    def test_convert_helpers(self):
        m = load("doc-to-md/scripts/convert.py")
        self.assertEqual(m.out_path(Path("课程/线代/第3章.pdf")).name, "第3章（全文）.md")
        self.assertEqual(m.pdf_pages(b"<< /Type /Pages /Count 2 >> << /Type /Page >> << /Type/Page /X 1 >>"), 2)
        self.assertTrue(m.quality("几个字", 10))
        self.assertTrue(any("乱码" in w for w in m.quality("(cid:12)" * 20 + "正文" * 500, 1)))
        self.assertEqual(m.quality("正文" * 500, 2), [])
        self.assertEqual(m.fix_cjk("北京⼤学，⼈民"), "北京大学，人民")
        epub = self.tmp / "书.epub"
        with zipfile.ZipFile(epub, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
            z.writestr("OEBPS/content.opf", '<package><metadata><dc:title>测试书</dc:title></metadata><manifest>'
                       '<item id="c2" href="c2.xhtml"/><item id="c1" href="c1.xhtml"/></manifest>'
                       '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
            z.writestr("OEBPS/c1.xhtml", "<html><head><style>x{}</style></head><body><h1>第一章</h1><p>开头&amp;正文</p></body></html>")
            z.writestr("OEBPS/c2.xhtml", "<html><body><h2>第二章</h2><ul><li>一</li><li>二</li></ul></body></html>")
        md = m.epub_to_md(epub)
        self.assertTrue(md.startswith("# 测试书"))
        self.assertLess(md.index("# 第一章"), md.index("## 第二章"))
        self.assertIn("开头&正文", md)
        self.assertIn("- 一", md)
        self.assertNotIn("x{}", md)

    def test_md2html(self):
        m = load("write/scripts/md2html.py")
        md = ("---\n类型: 草稿\n---\n# 标题\n\n第一段 [链接](https://example.com/a?x=1&y=2) 和 [公众号](https://mp.weixin.qq.com/s/x)。〔来自 [[笔记一]]〕\n\n"
              "- 一\n  - 一点一\n- 二\n\n1. 甲\n2. 乙\n\n| 甲 | 乙 |\n|---|---|\n| 1 | a \\| b |\n\n> [!note]- 折叠\n> 引用 **粗**\n\n```\ncode <x>\n```\n")
        html = m.to_html(md, "wechat", "标题")
        self.assertNotIn("来自", html)
        self.assertNotIn("类型: 草稿", html)
        self.assertIn("[1]</sup>", html)
        self.assertIn("https://example.com/a?x=1&amp;y=2", html.split("参考链接")[1])
        self.assertIn('href="https://mp.weixin.qq.com/s/x"', html)
        self.assertIn('style="', html)
        self.assertEqual(html.count("<ul"), 2)
        self.assertEqual(html.count("<ol"), 2)  # 有序列表一个，参考链接一个
        self.assertIn("a | b", html)
        self.assertIn("&lt;x&gt;", html)
        plain = m.to_html(md, "resume", "标题")
        self.assertIn("@page", plain)
        self.assertNotIn('style="', plain)

    def test_check_tone(self):
        m = load("write/scripts/check_tone.py")
        rules = m.load_rules()
        self.assertGreater(len(rules), 20)
        text = "---\n标题: 值得注意的是\n---\n在当今这个快速变化的时代，AI 扮演着重要角色。\n```\n值得注意的是\n```\n这不是工具，而是思维！\n"
        found = {f for _, f, _, _ in m.check(text, rules)}
        self.assertIn("扮演着重要角色", found)
        self.assertIn("！", found)
        self.assertTrue(any(f.startswith("在当今") for f in found))
        self.assertTrue(any(f.startswith("这不是") for f in found))
        self.assertNotIn("值得注意的是", found)  # frontmatter 和代码块里的不算


class TestSkillFiles(unittest.TestCase):
    def test_frontmatter(self):
        for d in sorted(SKILLS / n for n in MINE):
            with self.subTest(skill=d.name):
                text = (d / "SKILL.md").read_text(encoding="utf-8")
                self.assertTrue(text.startswith("---\n"))
                fm = text.split("---\n")[1]
                keys = [ln.split(":")[0] for ln in fm.strip().split("\n")]
                self.assertEqual(keys, ["name", "description"])
                self.assertIn(f"name: {d.name}\n", fm)

    def test_scripts_compile(self):
        for p in SKILLS.glob("*/scripts/*.py"):
            with self.subTest(script=p.name):
                compile(p.read_text(encoding="utf-8"), str(p), "exec")


if __name__ == "__main__":
    unittest.main()
