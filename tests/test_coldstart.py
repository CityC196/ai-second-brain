"""冷启动脚本的测试：探测、授权、盘点、抽取、建页、报告。

用临时目录当家目录（COLDSTART_HOME）和知识库，用假智能体建页，不碰本机真实的文件。
Word、PDF 这类要 MarkItDown 的不在这里测，只测纯文本、HTML 和几种导出包。
"""
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FAKE = REPO / "tests/fixtures/fake_agent.py"


class ColdStart(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = self.tmp / "库"
        shutil.copytree(REPO / "vault", self.vault, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        cfg = (self.vault / "_系统/配置.模板.toml").read_text(encoding="utf-8")
        cfg = cfg.replace('cli = "claude"', 'cli = "custom"')
        cfg = cfg.replace("custom_command = []", f"custom_command = [{json.dumps(sys.executable)}, {json.dumps(str(FAKE))}, \"{{prompt}}\"]")
        cfg = cfg.replace('dir = ""', f"dir = {json.dumps(str(self.tmp / 'history.git'))}")
        (self.vault / "_系统/配置.toml").write_text(cfg, encoding="utf-8")
        self.home = self.tmp / "home"
        self.plan_file = self.tmp / "fake.json"
        self.env = {**os.environ, "VAULT": str(self.vault), "COLDSTART_HOME": str(self.home), "COLDSTART_OS": "Linux",
                    "COLDSTART_VOLUMES": str(self.tmp / "vols"), "FAKE_PLAN": str(self.plan_file), "PYTHONIOENCODING": "utf-8"}
        (self.tmp / "vols").mkdir()
        self.fake(print="DONE: 新建 1 页，补了 0 页，候选 0 条")
        self.make_home()

    # ---------- 准备 ----------

    def w(self, rel, text="x", mtime=None):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if mtime:
            os.utime(p, (mtime, mtime))
        return p

    def make_home(self):
        self.w("Documents/毕业论文/开题报告.txt", "开题报告：基于大模型的知识库。指导老师：王老师。")
        self.w("Documents/毕业论文/论文.md", "# 论文\n密钥 sk-abcdefghijklmnopqrstuvwxyz0123 结束")
        self.w("Documents/毕业论文/论文副本.md", "# 论文\n密钥 sk-abcdefghijklmnopqrstuvwxyz0123 结束")
        self.w("Documents/课程/数据结构/课件.html", "<html><body><h1>第三讲 栈</h1><p>后进先出</p><script>x()</script></body></html>")
        self.w("Desktop/简历.txt", "姓名：张三\n身份证号：11010519491231002X\n密码：hunter2\n")
        self.w("Documents/我的密码.txt", "secret")
        self.w(".ssh/id_rsa", "PRIVATE")
        self.w("Documents/node_modules/a/readme.md", "x")
        self.w("Documents/私人/日记.txt", "不许读")
        self.w("Documents/code/爬虫/.git/logs/HEAD", "0 1 a <a@b> 1700000000 +0800\tcommit: init\n")
        self.w("Documents/code/爬虫/README.md", "# 爬虫 抓新闻")
        self.w("Documents/code/爬虫/main.py", "print(1)")
        self.w("Documents/照片/a.jpg", "jpg")
        self.w("Music/会议录音.m4a", "audio", mtime=time.mktime((2024, 3, 5, 10, 0, 0, 0, 0, -1)))
        self.w("Documents/导出/印象笔记.enex",
               '<en-export><note><title>读书计划</title><created>20230105T000000Z</created>'
               '<content><![CDATA[<en-note><div>今年读 20 本书</div></en-note>]]></content></note></en-export>')
        gpt = [{"title": "学装饰器", "create_time": 1700000000, "mapping": {
            "a": {"message": {"author": {"role": "user"}, "content": {"parts": ["装饰器怎么用"]}, "create_time": 1}},
            "b": {"message": {"author": {"role": "assistant"}, "content": {"parts": ["这样用"]}, "create_time": 2}}}}]
        self.w("Documents/导出/gpt/conversations.json", json.dumps(gpt, ensure_ascii=False))
        claude = [{"name": "租房", "created_at": "2025-02-03T10:00:00Z",
                   "chat_messages": [{"sender": "human", "text": "押一付三划算吗"}, {"sender": "assistant", "text": "看情况"}]}]
        self.w("Documents/导出/claude/conversations.json", json.dumps(claude, ensure_ascii=False))
        self.w("Documents/导出/My Clippings.txt",
               "思考，快与慢 (卡尼曼)\n- 您在位置 #10-11的标注 | 添加于 2021年1月1日\n\n系统一很快\n==========\n")
        z = self.home / "Documents/导出/notion.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("Export/项目计划.md", "# 项目计划\n做一个 app")
            f.writestr("Export/../../逃出去.md", "zip slip")
            f.writestr("Export/图.png", "png")

    def fake(self, **plan):
        self.plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    def run_cs(self, *args, ok=True):
        p = subprocess.run([sys.executable, str(self.vault / "_系统/工具/冷启动.py"), *args], cwd=self.vault, env=self.env,
                           capture_output=True, text=True, encoding="utf-8")
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def cfg(self):
        with open(self.vault / "_系统/配置.toml", "rb") as f:
            return tomllib.load(f).get("coldstart", {})

    def inv(self):
        return [json.loads(x) for x in (self.vault / "_系统/缓存/冷启动/清单.jsonl").read_text(encoding="utf-8").splitlines()]

    def write_plan(self, groups, skip=()):
        p = self.vault / "_系统/缓存/冷启动/计划.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"组": groups, "跳过": list(skip)}, ensure_ascii=False), encoding="utf-8")

    def H(self, rel):
        return str(self.home / rel)

    def full_flow(self):
        self.run_cs("授权", "documents", "desktop", str(self.home / "Music"), "--不读", self.H("Documents/私人"))
        self.run_cs("盘点")
        self.write_plan([
            {"名称": "毕业论文", "类别": "项目", "路径": [self.H("Documents/毕业论文")], "读": "全文"},
            {"名称": "数据结构", "类别": "课程", "路径": [self.H("Documents/课程/数据结构")], "读": "全文", "说明": "大二上"},
            {"名称": "简历", "类别": "个人资料", "路径": [self.H("Desktop/简历.txt")], "读": "全文"},
            {"名称": "导出包", "类别": "其他", "路径": [self.H("Documents/导出")], "读": "全文"},
            {"名称": "代码", "类别": "项目", "路径": [self.H("Documents/code")], "读": "清单"},
            {"名称": "录音", "类别": "其他", "路径": [self.H("Music")], "读": "转写"},
        ])
        self.run_cs("抽取")

    # ---------- 测试 ----------

    def test_detect_and_grant(self):
        out = json.loads(self.run_cs("探测", "--json").stdout)
        by = {s["id"]: s for s in out}
        self.assertEqual(by["documents"]["路径"], [self.H("Documents")])
        self.assertFalse(by["wechat"]["有"])
        self.assertEqual(by["全盘"]["路径"][0], str(self.home))
        p = self.run_cs("授权", "文稿", "不存在的来源", ok=False)
        self.assertEqual(p.returncode, 1)
        self.run_cs("授权", "文稿", "desktop", "--不读", self.H("Documents/私人"))
        c = self.cfg()
        self.assertEqual(c["sources"], ["文稿", "desktop"])
        self.assertEqual(c["exclude"], [self.H("Documents/私人")])
        self.run_cs("授权", "downloads", "--追加")
        self.assertEqual(self.cfg()["sources"], ["文稿", "desktop", "downloads"])
        self.assertIn("✓", self.run_cs("试读").stdout)

    def test_inventory_skips(self):
        self.run_cs("授权", "全盘", "documents", "--不读", self.H("Documents/私人"))
        out = self.run_cs("盘点").stdout
        paths = {r["路径"]: r for r in self.inv()}
        self.assertIn(self.H("Documents/毕业论文/开题报告.txt"), paths)
        self.assertEqual(paths[self.H("Documents/code/爬虫/README.md")]["类"], "说明")
        for bad in (".ssh/id_rsa", "Documents/我的密码.txt", "Documents/node_modules/a/readme.md", "Documents/私人/日记.txt",
                    "Documents/code/爬虫/main.py", "Documents/照片/a.jpg"):
            self.assertNotIn(self.H(bad), paths, bad)
        self.assertEqual(sum(1 for p in paths if p.startswith(self.H("Documents/毕业论文"))), 3)  # 全盘和文稿重叠只走一遍
        summary = (self.vault / "_系统/缓存/冷启动/盘点.md").read_text(encoding="utf-8")
        self.assertIn("毕业论文/", summary)
        self.assertIn("代码仓库", summary)
        self.assertIn("爬虫", summary)
        self.assertIn("密钥、密码类文件 1", summary)
        self.assertIn("图片 1", summary)
        self.assertIn("1 个代码仓库", out)
        # 增量
        self.w("Documents/毕业论文/新章节.md", "新的")
        self.assertIn("比上次盘点新增或改过的：1 个", (self.run_cs("盘点", "--增量") and
                                             (self.vault / "_系统/缓存/冷启动/盘点.md").read_text(encoding="utf-8")))

    def test_plan_validation(self):
        self.run_cs("授权", "documents")
        self.run_cs("盘点")
        self.write_plan([{"名称": "a/b", "类别": "乱写", "路径": [], "读": "全文"}])
        p = self.run_cs("抽取", ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("类别", p.stdout + p.stderr)
        self.assertIn("不能做文件名", p.stdout + p.stderr)

    def test_extract(self):
        self.full_flow()
        text = self.vault / "_系统/缓存/冷启动/文本"
        thesis = (text / "毕业论文/论文.md.md").read_text(encoding="utf-8")
        self.assertNotIn("sk-abc", thesis)
        self.assertIn("【已隐去：密钥】", thesis)
        cv = (text / "简历/简历.txt.md").read_text(encoding="utf-8")
        self.assertIn("【已隐去：身份证号】", cv)
        self.assertNotIn("hunter2", cv)
        page = (text / "数据结构/课件.html.md").read_text(encoding="utf-8")
        self.assertIn("第三讲 栈", page)
        self.assertNotIn("x()", page)
        self.assertIn("今年读 20 本书", (text / "导出包/印象笔记.enex#读书计划.md").read_text(encoding="utf-8"))
        self.assertIn("装饰器怎么用", (text / "导出包/gpt/conversations.json#2023-11.md").read_text(encoding="utf-8"))
        self.assertIn("押一付三", (text / "导出包/claude/conversations.json#2025-02.md").read_text(encoding="utf-8"))
        self.assertIn("系统一很快", (text / "导出包/My Clippings.txt#思考，快与慢 (卡尼曼).md").read_text(encoding="utf-8"))
        self.assertTrue(any(p.name == "项目计划.md.md" for p in text.rglob("*.md")))
        escaped = [p for p in self.tmp.rglob("*逃出去*") if self.vault not in p.parents]
        self.assertEqual(escaped, [])  # 压缩包里带 ../ 的不会解到库外
        batch = (self.vault / "_系统/缓存/冷启动/批次/毕业论文.md").read_text(encoding="utf-8")
        self.assertIn("开题报告.txt", batch)
        self.assertIn("file://", batch)
        self.assertIn("不用再读", batch)  # 论文副本和论文一样
        self.assertIn("大二上", (self.vault / "_系统/缓存/冷启动/批次/数据结构.md").read_text(encoding="utf-8"))
        listing = (self.vault / "_系统/缓存/冷启动/批次/代码.md").read_text(encoding="utf-8")
        self.assertIn("README.md", listing)
        self.assertIn("只列清单", listing)
        rec = self.vault / "录音收件箱/会议录音.m4a"
        self.assertTrue(rec.exists())
        self.assertEqual(dt.date.fromtimestamp(rec.stat().st_mtime), dt.date(2024, 3, 5))
        prog = json.loads((self.vault / "_系统/缓存/冷启动/进度.json").read_text(encoding="utf-8"))
        self.assertEqual(set(prog["批"]), {"毕业论文", "数据结构", "简历", "导出包", "代码"})

    def test_build_report_and_incremental(self):
        self.full_flow()
        self.fake(write={"项目/毕业论文/毕业论文 档案.md": "# 毕业论文\n", "我的思考/越界.md": "x",
                         "_系统/缓存/冷启动/建页记录.md": "- 某批：新建 [[毕业论文 档案]]\n"},
                  print="DONE: 新建 1 页，补了 0 页，候选 0 条")
        self.run_cs("建页", "--批", "毕业论文")
        self.assertTrue((self.vault / "项目/毕业论文/毕业论文 档案.md").exists())
        self.assertFalse((self.vault / "我的思考/越界.md").exists())  # 越界的被退回
        prompt = (self.vault / "_系统/缓存/fake_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("_系统/缓存/冷启动/批次/毕业论文.md", prompt)
        self.assertIn("「项目」", prompt)
        self.run_cs("建页")
        self.assertIn("完成 5 批", self.run_cs("状态").stdout)
        self.run_cs("报告")
        reports = list((self.vault / "每周").rglob("*冷启动.md"))
        self.assertEqual(len(reports), 1)
        self.assertIn("建好的（5 批）", reports[0].read_text(encoding="utf-8"))
        self.assertEqual(self.cfg()["done"], dt.date.today().isoformat())
        # 增量：只有新文件进新批次
        self.w("Documents/毕业论文/答辩.md", "答辩 PPT 提纲")
        self.run_cs("盘点", "--增量")
        self.run_cs("抽取")
        prog = json.loads((self.vault / "_系统/缓存/冷启动/进度.json").read_text(encoding="utf-8"))
        todo = {k for k, b in prog["批"].items() if b["状态"] != "完成"}
        self.assertEqual(todo, {"毕业论文"})
        batch = (self.vault / "_系统/缓存/冷启动/批次/毕业论文.md").read_text(encoding="utf-8")
        self.assertIn("答辩.md", batch)
        self.assertNotIn("开题报告", batch)

    def test_build_stops_after_failures_and_respects_lock(self):
        self.full_flow()
        lock = self.vault / "_系统/缓存/每日整理.lock"
        lock.write_text("2026-12-11 00:30", encoding="utf-8")
        p = self.run_cs("建页", ok=False)
        self.assertIn("每日整理正在跑", p.stdout)
        lock.unlink()
        self.fake(print="FAILED: 额度用完")
        p = self.run_cs("建页", ok=False)
        self.assertIn("连着 3 批", p.stdout)
        self.assertFalse(lock.exists())
        prog = json.loads((self.vault / "_系统/缓存/冷启动/进度.json").read_text(encoding="utf-8"))
        self.assertEqual(sum(1 for b in prog["批"].values() if b["状态"] == "失败"), 3)

    def test_received_files_and_placeholders(self):
        # Windows 上微信 4.x、QQ 收到的文件：只读 msg/file、FileRecv，不碰旁边的数据库
        self.env["COLDSTART_OS"] = "Windows"
        self.w("Documents/xwechat_files/wxid_abc/msg/file/2026-11/小组作业.txt", "第三组的分工")
        self.w("Documents/xwechat_files/wxid_abc/db_storage/message.txt", "聊天库")
        self.w("Documents/Tencent Files/12345/FileRecv/通知.txt", "开会通知")
        self.run_cs("授权", "wechat", "qq")
        self.run_cs("盘点")
        paths = {r["路径"] for r in self.inv()}
        self.assertIn(self.H("Documents/xwechat_files/wxid_abc/msg/file/2026-11/小组作业.txt"), paths)
        self.assertIn(self.H("Documents/Tencent Files/12345/FileRecv/通知.txt"), paths)
        # 回收站（Windows 上真名是 $Recycle.Bin，大小写和清单里不一样）不进
        self.w("Documents/$Recycle.Bin/S-1-5-21/删掉的.txt", "删了的东西")
        self.run_cs("授权", "documents", "--追加")
        self.run_cs("盘点")
        self.assertFalse(any("Recycle" in r["路径"] for r in self.inv()))
        self.assertFalse(any("db_storage" in p for p in paths))
        sys.path.insert(0, str(self.vault / "_系统/工具"))
        os.environ["VAULT"] = str(self.vault)
        import importlib, types
        cs = importlib.import_module("冷启动")
        self.addCleanup(lambda: sys.modules.pop("冷启动", None))
        # Windows：隐藏、系统属性和目录联接都不进
        cs.OS = "Windows"
        entry = lambda attrs, junction=False: types.SimpleNamespace(
            is_junction=lambda: junction, stat=lambda follow_symlinks=True: types.SimpleNamespace(st_file_attributes=attrs))
        self.assertTrue(cs.win_hidden(entry(0x2)))
        self.assertTrue(cs.win_hidden(entry(0x4)))
        self.assertTrue(cs.win_hidden(entry(0, junction=True)))
        self.assertFalse(cs.win_hidden(entry(0x10)))  # 普通文件夹
        cs.OS = "Darwin"
        self.assertFalse(cs.win_hidden(entry(0x2)))
        mac = types.SimpleNamespace(st_flags=0x40000000, st_size=10)
        self.assertTrue(cs.is_placeholder(mac))
        self.assertFalse(cs.is_placeholder(types.SimpleNamespace(st_flags=0, st_size=10)))
        self.assertTrue(cs.is_placeholder(types.SimpleNamespace(st_file_attributes=0x400000, st_size=10)))

    def test_skip_and_clean(self):
        self.full_flow()
        self.run_cs("清理")
        self.assertFalse((self.vault / "_系统/缓存/冷启动/文本").exists())
        self.assertTrue((self.vault / "_系统/缓存/冷启动/计划.json").exists())
        self.run_cs("跳过")
        self.assertEqual(self.cfg()["done"], "跳过")


if __name__ == "__main__":
    unittest.main()


def load_fallback():
    """doc-to-md 的 fallback.py：只测纯标准库的部分（老格式解析、RTF、zip 里的 XML），不用装 olefile 这些。"""
    import importlib.util
    path = REPO / "vault/_系统/技能/doc-to-md/scripts/fallback.py"
    spec = importlib.util.spec_from_file_location("skill_fallback", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fallback(unittest.TestCase):
    def setUp(self):
        self.m = load_fallback()

    def test_word97_piece_table(self):
        import struct
        word = bytearray(0x600)
        struct.pack_into("<H", word, 0, 0xA5EC)
        struct.pack_into("<H", word, 0x0A, 0x0200)  # 表格流用 1Table
        struct.pack_into("<H", word, 32, 14)  # csw
        struct.pack_into("<H", word, 34 + 28, 22)  # cslw
        struct.pack_into("<H", word, 34 + 28 + 2 + 88, 93)  # cbRgFcLcb
        latin, cjk = "Hello ", "前言\x13 HYPERLINK x \x14链接\x15结尾\r第二段\x07单元格"
        word[0x300:0x300 + len(latin)] = latin.encode("cp1252")
        word[0x400:0x400 + len(cjk) * 2] = cjk.encode("utf-16-le")
        cps = [0, len(latin), len(latin) + len(cjk)]
        pcds = struct.pack("<HIH", 0, 0x40000000 | (0x300 * 2), 0) + struct.pack("<HIH", 0, 0x400, 0)
        plc = struct.pack("<3I", *cps) + pcds
        clx = b"\x01" + struct.pack("<H", 2) + b"xx" + b"\x02" + struct.pack("<I", len(plc)) + plc
        table = b"\0" * 16 + clx
        struct.pack_into("<II", word, 154 + 33 * 8, 16, len(clx))
        self.assertEqual(self.m.doc_text(bytes(word), None, table), "Hello 前言链接结尾\n第二段\t单元格")
        struct.pack_into("<H", word, 0x0A, 0x0300)  # 加了密码
        with self.assertRaises(self.m.Fail):
            self.m.doc_text(bytes(word), None, table)

    def test_ppt97_records(self):
        import struct

        def rec(rtype, body, container=False):
            return struct.pack("<HHI", 0x000F if container else 0, rtype, len(body)) + body
        chars = lambda t: rec(0x0FA0, t.encode("utf-16-le"))
        inner = chars("单击此处编辑母版标题样式") + chars("本周进展\r完成抽取") + rec(0x0FA8, b"Recall 0.61") + chars("*") + chars("本周进展\r完成抽取")
        stream = rec(0x03E8, rec(0x0FF0, inner, True), True)
        self.assertEqual(self.m.ppt_text(stream), "本周进展\n完成抽取\n\nRecall 0.61")

    def test_rtf_gbk_and_unicode(self):
        body = "第一段".encode("gbk")
        esc = "".join(f"\\'{b:02x}" for b in body)
        rtf = ("{\\rtf1\\ansi\\ansicpg936{\\fonttbl{\\f0 SimSun;}}{\\*\\generator X;}\\f0 " + esc + "\\par \\uc1\\u20013?\\u25991?\\\n").encode("latin-1")
        rtf += "末尾".encode("gbk") + b"}"  # 没转义、直接写的 GBK 字节也要认
        self.assertEqual(self.m.rtf_text(rtf), "第一段\n中文\n末尾")

    def test_zip_xml(self):
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        doc = (f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>开题</w:t></w:r><w:r><w:instrText>PAGE</w:instrText></w:r>'
               f'<w:r><w:tab/><w:t>报告</w:t></w:r></w:p><w:p><w:r><w:t>第二段</w:t></w:r></w:p></w:body></w:document>')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", doc)
        with zipfile.ZipFile(buf) as z:
            self.assertEqual(self.m.zip_text(z), "开题\t报告\n第二段")
        t = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
        odt = f'<office:document-content xmlns:office="o" xmlns:text="{t}"><text:h>标题</text:h><text:p>正文<text:span>加粗</text:span>后面</text:p></office:document-content>'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("content.xml", odt)
        with zipfile.ZipFile(buf) as z:
            self.assertEqual(self.m.zip_text(z), "标题\n正文加粗后面")

    def test_gives_up_with_reason(self):
        self.m.soffice = lambda: None
        bad = Path(tempfile.mkdtemp()) / "坏掉的.ppt"
        self.addCleanup(shutil.rmtree, bad.parent, True)
        bad.write_bytes(b"x")
        r = self.m.one(bad, bad.with_suffix(".md"))
        self.assertFalse(r["ok"])
        self.assertIn("没装 LibreOffice", r["err"])
