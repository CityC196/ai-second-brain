"""三个读写外部材料的脚本的测试：对话记录.py、库体检.py、抓取.py。

对话记录读 tests/fixtures/对话记录/home 下造的样例会话（用 CHAT_LOG_HOME 指过去，不读本机真实记录）；
库体检在临时目录里造一个小库；抓取测本地 PDF / DOCX / EPUB 抽文字和一个公开网页（要 uv，网络不通就跳过）。
运行：python3 -m unittest tests/test_tools.py -v
"""
import datetime as dt
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "vault" / "_系统" / "工具"
FIXTURE_HOME = REPO / "tests" / "fixtures" / "对话记录" / "home"
UV = shutil.which("uv")


def run(args, env=None, timeout=120):
    e = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "VAULT")}
    e.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", **(env or {})})
    return subprocess.run(args, env=e, capture_output=True, text=True, encoding="utf-8", timeout=timeout)


# ---------- 对话记录 ----------

class ChatLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        # 复制时不保留修改时间：脚本会跳过开始那天之前就没改过的文件
        shutil.copytree(FIXTURE_HOME, self.home, copy_function=shutil.copy)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def chat(self, *args):
        env = {"CHAT_LOG_HOME": str(self.home)}
        if os.name != "nt":
            env["TZ"] = "Asia/Shanghai"  # 样例时间是 UTC 10:00–12:00，在东八区是 12 月 1 日晚上
        p = run([sys.executable, str(TOOLS / "对话记录.py"), *args], env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_one_day(self):
        out = self.chat("2026-12-01")
        first = out.splitlines()[0]
        self.assertIn("共 5 个会话", first)
        for part in ("Claude Code 2", "Codex 2", "Gemini CLI 1", "OpenCode 0"):
            self.assertIn(part, first)
        # Claude Code：系统提醒、sidechain、meta、任务通知、别的日子都不进来；粘贴内容标出来
        self.assertIn("帮我把周报整理一下", out)
        self.assertIn("〔粘贴开始〕我自己写的想法〔粘贴结束〕", out)
        self.assertIn("周报改好了，已提交。", out)
        self.assertNotIn("好的，我先看看。", out)  # 只留每轮最后的回复
        for bad in ("系统提醒", "子代理", "meta 内容", "后台任务", "前几天的问题", "无人值守", "工作树里的子会话"):
            self.assertNotIn(bad, out)
        self.assertEqual(out.count("帮我把周报整理一下"), 1)  # 分叉复制的按 uuid 去重
        self.assertIn("分叉后的新问题", out)
        # Codex：注入的规则、附件说明、浏览器状态都去掉；exec 和子智能体跳过
        self.assertEqual(out.count("修一下登录页的报错"), 1)
        self.assertIn("为什么会这样？", out)
        self.assertIn("（回答 AI 的提问）继续，但先备份", out)
        self.assertIn("登录页修好了。", out)
        self.assertNotIn("我先看看代码。", out)
        for bad in ("AGENTS.md", "environment_context", "Files mentioned", "in-app-browser", "user_instructions",
                    "exec 发起的任务", "子智能体的任务"):
            self.assertNotIn(bad, out)
        self.assertEqual(out.count("解释一下这个函数"), 1)
        self.assertIn("这个函数负责解析参数。", out)
        self.assertIn("改过的文件：login.py", out)
        self.assertIn("改过的文件：app.py", out)
        # Gemini：撤回的消息不算，项目路径从 .project_root 来
        self.assertIn("用 Gemini 查个问题", out)
        self.assertNotIn("这句后来撤回了", out)
        self.assertIn("/Users/test/gem", out)
        self.assertIn("改过的文件：结论.md", out)
        # 动手信号
        self.assertEqual(out.count("改文件 1 次、命令 1 次、提交或开 PR 1 次"), 3)
        self.assertIn("改文件 1 次、命令 1 次、提交或开 PR 0 次", out)

    def test_range_and_output_file(self):
        target = self.tmp / "out" / "记录.md"
        self.assertEqual(self.chat("2026-11-28", "2026-12-01", str(target)), "")
        text = target.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# 2026-11-28 到 2026-12-01 "))
        self.assertIn("前几天的问题", text)
        self.assertIn("帮我把周报整理一下", text)

    def test_other_day_empty(self):
        out = self.chat("2026-11-20")
        self.assertIn("共 0 个会话", out.splitlines()[0])

    def test_opencode_sqlite(self):
        base = self.home / ".local/share/opencode"
        base.mkdir(parents=True)
        ms = lambda h: int(dt.datetime(2026, 12, 1, h, tzinfo=dt.timezone.utc).timestamp() * 1000)  # noqa: E731
        db = sqlite3.connect(base / "opencode.db")
        db.executescript("""
            create table session_v2 (id text primary key, parent_id text, directory text, title text, time_created integer);
            create table session_message (id text primary key, session_id text, type text, seq integer, time_created integer, data text);
            create table session_part (message_id text, session_id text, ordinal integer, type text, time_created integer, data text);
        """)
        db.execute("insert into session_v2 values ('ses_main', null, '/Users/test/oc', 't', ?)", (ms(10),))
        db.execute("insert into session_v2 values ('ses_sub', 'ses_main', '/Users/test/oc', 't', ?)", (ms(10),))
        rows = [
            ("msg_1", "ses_main", "user", 1, ms(10), {"text": "OpenCode 里的问题", "time": {"created": ms(10)}}),
            ("msg_2", "ses_main", "assistant", 2, ms(10) + 1000, {"content": [
                {"type": "reasoning", "text": "想一想"},
                {"type": "tool", "id": "c1", "name": "bash", "state": {"status": "completed", "input": {"command": "git commit -m o"}}},
                {"type": "text", "text": "OpenCode 的回答"}]}),
            ("msg_3", "ses_sub", "user", 1, ms(10), {"text": "子会话的任务，不该出现"}),
        ]
        for mid, sid, typ, seq, t, data in rows:
            db.execute("insert into session_message values (?,?,?,?,?,?)", (mid, sid, typ, seq, t, json.dumps(data, ensure_ascii=False)))
        db.execute("insert into session_part values ('msg_2','ses_main',9,'tool',?,?)",
                   (ms(10), json.dumps({"type": "tool", "name": "edit", "state": {"input": {"filePath": "/Users/test/oc/x.py"}}})))
        db.commit()
        db.close()
        out = self.chat("2026-12-01")
        self.assertIn("OpenCode 1", out.splitlines()[0])
        self.assertIn("OpenCode 里的问题", out)
        self.assertIn("OpenCode 的回答", out)
        self.assertIn("改过的文件：x.py", out)
        self.assertNotIn("子会话的任务", out)

    def test_opencode_json_storage(self):
        st = self.home / ".local/share/opencode/storage"
        created = int(dt.datetime(2026, 12, 1, 11, tzinfo=dt.timezone.utc).timestamp() * 1000)
        files = {
            "session/proj1/ses_a.json": {"id": "ses_a", "directory": "/Users/test/ocold", "time": {"created": created}},
            "message/ses_a/msg_a1.json": {"id": "msg_a1", "sessionID": "ses_a", "role": "user", "time": {"created": created}},
            "message/ses_a/msg_a2.json": {"id": "msg_a2", "sessionID": "ses_a", "role": "assistant", "time": {"created": created + 5000}},
            "part/msg_a1/prt_1.json": {"type": "text", "text": "旧版 OpenCode 的问题"},
            "part/msg_a1/prt_2.json": {"type": "text", "text": "附带的文件内容，不该出现", "synthetic": True},
            "part/msg_a2/prt_3.json": {"type": "tool", "tool": "bash", "state": {"input": {"command": "ls"}}},
            "part/msg_a2/prt_4.json": {"type": "text", "text": "旧版的回答"},
        }
        for rel, data in files.items():
            p = st / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        out = self.chat("2026-12-01")
        self.assertIn("OpenCode 1", out.splitlines()[0])
        self.assertIn("旧版 OpenCode 的问题", out)
        self.assertIn("旧版的回答", out)
        self.assertNotIn("附带的文件内容", out)


# ---------- 库体检 ----------

class VaultCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        v = self.vault = self.tmp / "库"
        today = dt.date.today()

        def w(rel, text):
            p = v / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

        week = "每周/2026-11-30_12-06/"
        w("AGENTS.md", "# 规则\n\n见 `每周/`、`_系统/规则/不存在的规则.md`，跑 `uv run _系统/工具/没有的脚本.py <日期>`，"
                       "配置在 `_系统/配置.toml`。\n")
        w("_系统/规则/随记.md", "# 随记\n" + "一行\n" * 250)
        w("_系统/日志.md", f"- {today} 00:30 【没跑成】随记：智能体超时\n- 2020-01-01 00:30 【没跑成】很久以前的\n"
                          f"- {today} 00:31 每日整理跑完了，没有【没跑成】。\n")
        w(week + "2026-12-01 随记.md", "# 随记\n\n- [[不存在的笔记]]\n- [[2026-12-01 录音：组会#全文|组会]]\n"
                                        "- [文章](../../阅读/没有这篇.md)\n- [官网](https://example.com)\n"
                                        "```\n[[代码块里的不算]]\n```\n")
        w(week + "2026-12-01 录音：组会.md", "# 组会\n\n## 全文\n[00:15] 说话人1：我觉得这个方向值得做，\n"
                                              "[00:20] 说话人1：因为用户真的需要。\n")
        w("我的思考/职业/读研还是工作.md",
          "# 读研还是工作\n\n## 张三怎么说\n\n### z1\n- 原话：「我觉得这个方向值得做，因为用户真的需要。」\n"
          "- 出处：[[2026-12-01 录音：组会]] 00:15\n\n### z2\n- 原话：「这句话录音里没有」\n"
          "- 出处：[[2026-12-01 录音：组会]] 00:30\n\n### z3\n- 原话：「没写出处的一句」\n")
        w("阅读/01-文章.md", "[[读研还是工作]]\n")
        w("阅读/笔记 2026.12.01.md", "[[01-文章]]\n")
        w("阅读/总结 2026-12-01.md", "[[笔记 2026.12.01]]\n")
        w("阅读/重复.md", "[[总结 2026-12-01]] [[a~b]]\n")
        w("生活/重复.md", "[[重复]]\n")
        w("生活/a~b.md", "x\n")
        w("阅读/孤立.md", "没人链我\n")
        w("项目/知识库/知识库 档案.md", "入口页\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_finds_problems(self):
        p = run([sys.executable, str(TOOLS / "库体检.py"), str(self.vault), "--all"])
        self.assertEqual(p.returncode, 0, p.stderr)
        out = p.stdout
        self.assertNotIn("检查出错", out)
        self.assertIn("1. 断链：2 处", out)
        self.assertIn("[[不存在的笔记]]", out)
        self.assertIn("[[../../阅读/没有这篇.md]]", out)
        self.assertNotIn("代码块里的不算", out)
        self.assertIn("2. 规则里指向不存在的路径：2 处", out)
        self.assertIn("_系统/规则/不存在的规则.md", out)
        self.assertIn("_系统/工具/没有的脚本.py", out)
        self.assertNotIn("配置.toml", out)  # 跑起来才生成的不算
        self.assertIn("3. 孤立页：4 篇（阅读 2，每周 1，生活 1）", out)  # 生活/重复.md 只链了自己
        self.assertIn("4. 原话在出处里找不到：1 处（共 3 条原话）", out)
        self.assertIn("这句话录音里没有", out)
        self.assertIn("原话下面没有出处链接：1 处", out)
        self.assertIn("5. 最近 7 天没跑成的：1 处", out)
        self.assertIn("智能体超时", out)
        self.assertIn("名字以数字编号开头：1 处", out)
        self.assertIn("名字里带 ~：1 处", out)
        self.assertIn("笔记 2026.12.01.md（日期不是 YYYY-MM-DD）", out)
        self.assertIn("总结 2026-12-01.md（日期不在开头）", out)
        self.assertIn("重名的 .md：1 处", out)
        self.assertIn("_系统/规则/随记.md：251 行", out)

    def test_template_runs(self):
        p = run([sys.executable, str(TOOLS / "库体检.py")])
        self.assertEqual(p.returncode, 0)
        self.assertIn("1. 断链", p.stdout)
        self.assertNotIn("检查出错", p.stdout)

    def test_missing_vault_exit_zero(self):
        p = run([sys.executable, str(TOOLS / "库体检.py"), str(self.tmp / "没有这个库")])
        self.assertEqual(p.returncode, 0)


# ---------- 抓取 ----------

def make_pdf(lines):
    """手写一个只有一页、用 Helvetica 写几行英文的 PDF。"""
    ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for i, line in enumerate(lines):
        ops += ([] if i == 0 else ["0 -18 Td"]) + [f"({line}) Tj"]
    stream = "\n".join(ops + ["ET"]).encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def make_docx(path):
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    doc = (f'<?xml version="1.0" encoding="UTF-8"?><w:document {w}><w:body>'
           '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第一章 测试</w:t></w:r></w:p>'
           '<w:p><w:r><w:t>这是 DOCX 正文，</w:t></w:r><w:r><w:t>分成两段文字。</w:t></w:r></w:p>'
           '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>甲</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>乙</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
           '</w:body></w:document>')
    core = ('<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties '
            'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/">'
            '<dc:title>DOCX 测试文档</dc:title><dc:creator>张三</dc:creator>'
            '<dcterms:created>2026-12-01T08:00:00Z</dcterms:created></cp:coreProperties>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", doc)
        z.writestr("docProps/core.xml", core)


def make_epub(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>EPUB 测试书</dc:title>'
                   '<dc:creator>李四</dc:creator></metadata><manifest>'
                   '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                   '<spine><itemref idref="c1"/></spine></package>')
        z.writestr("OEBPS/ch1.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>第一章</h1>'
                   '<p>EPUB 正文第一段。</p></body></html>')


@unittest.skipUnless(UV, "没有 uv，跳过抓取的测试")
class FetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.vault = cls.tmp / "库"
        (cls.vault / "_系统").mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def fetch(self, arg):
        p = run([UV, "run", "--quiet", str(TOOLS / "抓取.py"), arg], env={"VAULT": str(self.vault)}, timeout=900)
        lines = [x for x in p.stdout.strip().splitlines() if x.startswith("{")]
        self.assertTrue(lines, f"没有 JSON 输出：{p.stdout}\n{p.stderr}")
        return p.returncode, json.loads(lines[-1])

    def check_cache(self, res):
        path = Path(res["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.parent.resolve(), (self.vault / "_系统" / "缓存" / "抓取").resolve())
        return path.read_text(encoding="utf-8")

    def test_local_pdf(self):
        f = self.tmp / "测试.pdf"
        f.write_bytes(make_pdf(["Hello PDF extraction test, line one.", "Second line with more words here."]))
        code, res = self.fetch(str(f))
        self.assertEqual(code, 0, res)
        self.assertEqual(res["type"], "pdf")
        self.assertEqual(res["title"], "测试")
        self.assertIn("Second line with more words", self.check_cache(res))

    def test_local_docx(self):
        f = self.tmp / "文档.docx"
        make_docx(f)
        code, res = self.fetch(str(f))
        self.assertEqual(code, 0, res)
        self.assertEqual((res["type"], res["title"], res["author"], res["published"]), ("docx", "DOCX 测试文档", "张三", "2026-12-01"))
        text = self.check_cache(res)
        self.assertIn("## 第一章 测试", text)
        self.assertIn("这是 DOCX 正文，分成两段文字。", text)
        self.assertIn("| 甲 | 乙 |", text)

    def test_local_epub(self):
        f = self.tmp / "书.epub"
        make_epub(f)
        code, res = self.fetch(str(f))
        self.assertEqual(code, 0, res)
        self.assertEqual((res["type"], res["title"], res["author"]), ("epub", "EPUB 测试书", "李四"))
        self.assertIn("EPUB 正文第一段。", self.check_cache(res))

    def test_bad_file_reports_error(self):
        f = self.tmp / "坏的.docx"
        f.write_text("不是 zip", encoding="utf-8")
        code, res = self.fetch(str(f))
        self.assertEqual(code, 1)
        self.assertIn("DOCX", res["error"])

    def test_public_web_page(self):
        url = "https://docs.python.org/3/tutorial/appetite.html"
        try:
            socket.create_connection(("docs.python.org", 443), timeout=5).close()
        except OSError:
            self.skipTest("网络不通")
        code, res = self.fetch(url)
        if code != 0 and "连不上" in res.get("error", ""):
            self.skipTest("网络不通：" + res["error"])
        self.assertEqual(code, 0, res)
        self.assertEqual(res["type"], "web")
        self.assertIn("Appetite", res["title"])
        self.assertIn("Python", self.check_cache(res))


if __name__ == "__main__":
    unittest.main()
