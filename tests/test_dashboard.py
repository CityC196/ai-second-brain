"""审批台本地版的测试：服务器的增删改查、编号编码、上传、令牌，导出脚本和 决定.py 在样例库上跑通。

运行：python3 -m unittest tests/test_dashboard.py -v
"""
import datetime
import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

sys.dont_write_bytecode = True  # 载入脚本时不在仓库里留 __pycache__

REPO = Path(__file__).resolve().parents[1]
VAULT = REPO / "vault"
DASH = VAULT / "_系统" / "审批台"
TOOLS = VAULT / "_系统" / "工具"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "样例库"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = load(DASH / "server.py", "dashboard_server")


class Running:
    """在后台线程里起一个服务器，测完关掉。"""

    def __init__(self, root, token=None):
        self.srv = S.make_server(root, "127.0.0.1", 0, token)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = dict(headers or {}, **{"Content-Type": "application/json"})
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r, data

    def json(self, method, path, body=None, headers=None):
        st, r, data = self.req(method, path, body, headers)
        return st, (json.loads(data) if data else None)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def doc_url(col, doc_id):
    return f"/api/{col}/{quote(doc_id, safe='')}"


class TempVault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "库"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()


class ServerTest(TempVault):
    def setUp(self):
        super().setUp()
        self.s = Running(self.root)

    def tearDown(self):
        self.s.close()
        super().tearDown()

    def test_pages(self):
        st, r, body = self.s.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", r.getheader("Content-Type"))
        self.assertIn("shim.js", body.decode())
        self.assertEqual(self.s.req("GET", "/upload")[0], 200)
        st, r, _ = self.s.req("GET", "/shim.js")
        self.assertEqual((st, r.getheader("Content-Type").split(";")[0]), (200, "text/javascript"))
        self.assertEqual(self.s.req("GET", "/server.py")[0], 404)
        st, r, body = self.s.req("GET", "/d3.min.js")
        self.assertEqual(st, 200)
        self.assertIn(b"d3js.org", body[:400])
        self.assertEqual(self.s.req("GET", "/api")[0], 404)

    def test_crud(self):
        st, _ = self.s.json("PUT", doc_url("decisions", "Z1"), {"decision": "对", "submitted": False})
        self.assertEqual(st, 200)
        st, body = self.s.json("GET", "/api/decisions")
        self.assertEqual(body["docs"], [{"id": "Z1", "data": {"decision": "对", "submitted": False}}])
        st, body = self.s.json("GET", doc_url("decisions", "Z1"))
        self.assertEqual(body["data"]["decision"], "对")
        st, body = self.s.json("PUT", doc_url("decisions", "Z1"), {"comment": "整份换掉"})
        self.assertEqual(self.s.json("GET", doc_url("decisions", "Z1"))[1]["data"], {"comment": "整份换掉"})
        st, body = self.s.json("DELETE", doc_url("decisions", "Z1"))
        self.assertEqual((st, body["existed"]), (200, True))
        self.assertEqual(self.s.json("GET", doc_url("decisions", "Z1"))[0], 404)
        self.assertEqual(self.s.json("GET", "/api/decisions")[1]["docs"], [])
        self.assertEqual(self.s.json("DELETE", doc_url("decisions", "Z1"))[1]["existed"], False)

    def test_patch_merges(self):
        self.s.json("PUT", doc_url("decisions", "say-p0001"), {"text": "旧", "nested": {"x": 1}, "applied": True})
        st, body = self.s.json("PATCH", doc_url("decisions", "say-p0001"), {"nested": {"y": 2}, "submitted": True})
        self.assertEqual(st, 200)
        want = {"text": "旧", "nested": {"y": 2}, "applied": True, "submitted": True}
        self.assertEqual(body["data"], want)
        self.assertEqual(json.loads((self.root / "_系统/数据/decisions/say-p0001.json").read_text("utf-8")), want)
        st, body = self.s.json("PATCH", doc_url("decisions", "new"), {"a": 1})
        self.assertEqual((st, body["data"]), (200, {"a": 1}))

    def test_bad_bodies(self):
        self.assertEqual(self.s.json("PUT", doc_url("decisions", "x"), [1, 2])[0], 400)
        st, _, _ = self.s.req("PUT", doc_url("decisions", "x"), b"{not json", {"Content-Type": "application/json"})
        self.assertEqual(st, 400)
        self.assertEqual(self.s.json("GET", "/api/bad.name")[0], 400)

    def test_id_encoding(self):
        ids = ["../../etc/passwd", "a/b", "中文 编号", "50%", "x.y", "say-2026-12-11", "..x", "~/.ssh"]
        for i in ids:
            self.assertEqual(self.s.json("PUT", doc_url("decisions", i), {"id": i})[0], 200, i)
        got = self.s.json("GET", "/api/decisions")[1]["docs"]
        self.assertEqual(sorted(d["id"] for d in got), sorted(ids))
        self.assertTrue(all(d["data"]["id"] == d["id"] for d in got))
        folder = self.root / "_系统/数据/decisions"
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(len(names), len(ids))
        self.assertTrue(all(p.is_file() and p.parent == folder for p in folder.iterdir()))
        self.assertIn("say-2026-12-11.json", names)
        self.assertIn("x%2Ey.json", names)
        self.assertTrue(all(not n.startswith(".") and "/" not in n for n in names))
        self.assertFalse((self.root / "etc").exists())
        self.assertFalse((self.root / "_系统/数据/etc").exists())
        for bad in (".", ".."):
            self.assertEqual(self.s.json("PUT", f"/api/decisions/{bad}", {"a": 1})[0], 400)
        self.assertEqual(self.s.json("PUT", doc_url("..%2Fx", "a"), {"a": 1})[0], 400)
        self.assertEqual(self.s.json("PUT", doc_url("decisions", "长" * 80), {"a": 1})[0], 400)

    def test_etag_and_limit(self):
        for i in ("a", "b", "c"):
            self.s.json("PUT", doc_url("items", i), {"n": i})
        st, r, _ = self.s.req("GET", "/api/items")
        tag = r.getheader("ETag")
        self.assertEqual(self.s.req("GET", "/api/items", headers={"If-None-Match": tag})[0], 304)
        self.s.json("PATCH", doc_url("items", "a"), {"m": 1})
        st, r, _ = self.s.req("GET", "/api/items", headers={"If-None-Match": tag})
        self.assertEqual(st, 200)
        self.assertNotEqual(r.getheader("ETag"), tag)
        self.assertEqual([d["id"] for d in self.s.json("GET", "/api/items?limit=2")[1]["docs"]], ["a", "b"])

    def test_upload_places_files(self):
        def up(name, data=b"hello"):
            return self.s.json("POST", "/api/upload", data, {"X-File-Name": quote(name), "Content-Type": "application/octet-stream"})
        st, body = up("周会 录音.m4a", b"\x00\x01audio")
        self.assertEqual((st, body["kind"], body["path"]), (200, "录音", "录音收件箱/周会 录音.m4a"))
        self.assertEqual((self.root / "录音收件箱/周会 录音.m4a").read_bytes(), b"\x00\x01audio")
        self.assertEqual(up("课堂.MOV")[1]["path"], "录音收件箱/课堂.MOV")
        self.assertEqual(up("讲义.pdf")[1]["path"], "讲义.pdf")
        self.assertEqual(up("讲义.pdf")[1]["path"], "讲义 2.pdf")
        self.assertEqual(up("讲义.pdf")[1]["path"], "讲义 3.pdf")
        self.assertEqual(up("../../evil.sh")[1]["path"], "evil.sh")
        self.assertEqual(up("..\\..\\win.txt")[1]["path"], "win.txt")
        self.assertEqual(up("a:b?<c>.txt")[1]["path"], "a_b__c_.txt")
        self.assertEqual(up(".bashrc")[1]["path"], "bashrc")
        st, body = self.s.json("POST", "/api/upload?name=" + quote("用网址传.txt"), b"x", {"Content-Type": "application/octet-stream"})
        self.assertEqual(body["path"], "用网址传.txt")
        self.assertFalse((self.root.parent / "evil.sh").exists())
        self.assertEqual([p.name for p in self.root.rglob(".上传中-*")], [])
        recent = self.s.json("GET", "/api/uploads")[1]["docs"]
        self.assertEqual(len(recent), 10)
        self.assertEqual({d["data"]["kind"] for d in recent}, {"录音", "文件"})

    def test_upload_limits(self):
        st, body = self.s.json("POST", "/api/upload", b"", {"X-File-Name": "a.txt"})
        self.assertEqual(st, 400)
        c = http.client.HTTPConnection("127.0.0.1", self.s.port, timeout=10)
        c.putrequest("POST", "/api/upload")
        c.putheader("X-File-Name", "big.mp4")
        c.putheader("Content-Length", str(3 * 1024 ** 3))
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.status, 413)
        c.close()
        c = http.client.HTTPConnection("127.0.0.1", self.s.port, timeout=10)
        c.putrequest("POST", "/api/upload")
        c.endheaders()
        self.assertEqual(c.getresponse().status, 411)
        c.close()
        self.assertFalse((self.root / "录音收件箱").exists() and any((self.root / "录音收件箱").iterdir()))

    def test_note(self):
        st, body = self.s.json("POST", "/api/note", {"text": "  想到一件事\n第二行  "})
        self.assertEqual(st, 200)
        self.assertRegex(body["name"], r"^\d{4}-\d{2}-\d{2} \d{4} 随手记\.md$")
        self.assertEqual((self.root / body["path"]).read_text("utf-8"), "想到一件事\n第二行\n")
        st, body2 = self.s.json("POST", "/api/note", "纯文本也行".encode(), {"Content-Type": "text/plain; charset=utf-8"})
        self.assertEqual(st, 200)
        self.assertNotEqual(body["name"], body2["name"])
        self.assertEqual(len(list(self.root.glob("* 随手记*.md"))), 2)
        self.assertEqual(self.s.json("POST", "/api/note", {"text": "   "})[0], 400)
        kinds = [d["data"]["kind"] for d in self.s.json("GET", "/api/uploads")[1]["docs"]]
        self.assertEqual(kinds, ["随手记", "随手记"])

    def test_config(self):
        self.assertEqual(self.s.json("GET", "/api/config")[1], {"assistant_name": "AI", "daily_time": "00:30"})
        cfg = self.root / "_系统/配置.toml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('[dashboard]\nport = 9001\nlan = true\nassistant_name = "小智"  # 称呼\n\n[schedule]\ndaily = "7:05"\n', "utf-8")
        self.assertEqual(self.s.json("GET", "/api/config")[1], {"assistant_name": "小智", "daily_time": "07:05"})
        full = S.read_config(self.root)
        self.assertEqual((full["port"], full["lan"]), (9001, True))
        cfg.write_text("[dashboard\nthis is = broken", "utf-8")
        self.assertEqual(self.s.json("GET", "/api/config")[1], {"assistant_name": "AI", "daily_time": "00:30"})
        cfg.write_text('[schedule]\ndaily = "25:00"\n', "utf-8")
        self.assertEqual(S.read_config(self.root)["daily_time"], "00:30")

    def test_mini_toml(self):
        # Python 3.10 没有 tomllib 时用的简易解析
        got = S._mini_toml('# 注释\n[dashboard]\nport = 8770\nlan = false\nassistant_name = "小 # 智"\n[schedule]\ndaily = \'06:00\' # 早上\n')
        self.assertEqual(got, {"dashboard": {"port": 8770, "lan": False, "assistant_name": "小 # 智"}, "schedule": {"daily": "06:00"}})

    def test_cross_site_writes_rejected(self):
        st, _ = self.s.json("PUT", doc_url("decisions", "x"), {"a": 1}, {"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.s.json("POST", "/api/note", {"text": "x"}, {"Origin": "null"})
        self.assertEqual(st, 403)
        st, _ = self.s.json("PUT", doc_url("decisions", "x"), {"a": 1}, {"Origin": f"http://127.0.0.1:{self.s.port}"})
        self.assertEqual(st, 200)
        st, _, _ = self.s.req("GET", "/api/decisions", headers={"Host": "evil.example"})
        self.assertEqual(st, 403)
        self.assertEqual(self.s.req("GET", "/", headers={"Host": f"localhost:{self.s.port}"})[0], 200)

    def test_atomic_write_leaves_no_temp(self):
        for n in range(20):
            self.s.json("PATCH", doc_url("decisions", "a"), {"n": n})
        self.assertEqual([p.name for p in (self.root / "_系统/数据/decisions").iterdir()], ["a.json"])


class TokenTest(TempVault):
    TOKEN = "test-token-0123456789abcdef"

    def setUp(self):
        super().setUp()
        self.s = Running(self.root, self.TOKEN)

    def tearDown(self):
        self.s.close()
        super().tearDown()

    def test_token_required(self):
        self.assertEqual(self.s.req("GET", "/")[0], 401)
        self.assertEqual(self.s.req("GET", "/?t=wrong")[0], 401)
        self.assertEqual(self.s.req("GET", "/api/decisions")[0], 401)
        self.assertEqual(self.s.req("PUT", doc_url("decisions", "x"), b"{}", {"Content-Type": "application/json"})[0], 401)

    def test_token_in_url_becomes_cookie(self):
        st, r, _ = self.s.req("GET", f"/upload?t={self.TOKEN}&x=1")
        self.assertEqual(st, 302)
        self.assertEqual(r.getheader("Location"), "/upload?x=1")
        cookie = r.getheader("Set-Cookie")
        self.assertIn(f"sb_token={self.TOKEN}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(self.s.req("GET", "/", headers={"Cookie": f"sb_token={self.TOKEN}"})[0], 200)
        self.assertEqual(self.s.req("GET", "/api/decisions", headers={"Cookie": f"other=1; sb_token={self.TOKEN}"})[0], 200)
        self.assertEqual(self.s.req("GET", "/", headers={"Cookie": "sb_token=wrong"})[0], 401)

    def test_token_header_and_query_for_api(self):
        self.assertEqual(self.s.req("GET", "/api/decisions", headers={"X-Token": self.TOKEN})[0], 200)
        self.assertEqual(self.s.req("GET", f"/api/decisions?t={self.TOKEN}")[0], 200)
        st, _, _ = self.s.req("POST", f"/api/upload?t={self.TOKEN}", b"abc", {"X-File-Name": "a.txt"})
        self.assertEqual(st, 200)
        self.assertEqual((self.root / "a.txt").read_bytes(), b"abc")

    def test_lan_mode_accepts_any_host(self):
        self.assertEqual(self.s.req("GET", "/", headers={"Host": "192.168.1.5:8765", "X-Token": self.TOKEN})[0], 200)

    def test_load_token_persists(self):
        t1 = S.load_token(self.root)
        t2 = S.load_token(self.root)
        self.assertEqual(t1, t2)
        self.assertGreaterEqual(len(t1), 16)
        path = self.root / "_系统/数据/.token"
        if os.name != "nt":  # Windows 没有 Unix 权限位
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


def run_tool(root, script, *args, stdin=None):
    env = dict(os.environ, VAULT=str(root))
    return subprocess.run([sys.executable, str(TOOLS / script), *args], cwd=root, env=env, input=stdin,
                          capture_output=True, text=True, timeout=60)


class ExportTest(TempVault):
    def setUp(self):
        super().setUp()
        shutil.copytree(FIXTURE, self.root, dirs_exist_ok=True)
        self.data = self.root / "_系统/数据"
        for col, name in (("items", "OLD9"), ("todos", "todo-old"), ("thinking", "p9999"), ("decisions", "Z3"), ("meta", "status")):
            (self.data / col).mkdir(parents=True, exist_ok=True)
            (self.data / col / f"{name}.json").write_text('{"old": true}\n', "utf-8")

    def docs(self, col):
        return {p.stem: json.loads(p.read_text("utf-8")) for p in (self.data / col).glob("*.json")}

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_items(self):
        out = self.ok(run_tool(self.root, "待审导出.py"))
        self.assertIn("导出 4 条", out)
        items = self.docs("items")
        self.assertEqual(sorted(items), ["H1", "Q1", "T1", "Z3"])
        today = datetime.date.today()
        self.assertEqual(items["H1"]["section"], "话题候选")
        self.assertEqual(items["H1"]["options"], ["建这个话题", "挂到已有的话题", "不建"])
        self.assertEqual(items["H1"]["day"], (today - datetime.timedelta(days=1)).isoformat())
        self.assertEqual(items["H1"]["body"], ["来自：和同学吃饭时聊的"])
        self.assertEqual((items["T1"]["group"], items["T1"]["body"], items["T1"]["day"]), ("组会录音", ["来自：组会录音"], "2026-12-09"))
        self.assertEqual(items["Z3"]["day"], "2026-12-09")
        self.assertEqual(items["Q1"]["options"], [])
        # 清单本身：补了编号、过期的挪走、条数表重算
        text = (self.root / "_系统/待审/待审清单.md").read_text("utf-8")
        self.assertIn("- [ ] **H1** 自动驾驶为什么迟迟落不了地", text)
        self.assertIn("## 过期", text)
        self.assertIn("| 做法候选 | Z3 | 1 |", text)
        self.assertIn("| 打算删的 | — | 0 |", text)
        self.assertEqual(json.loads((self.root / "_系统/待审/编号.json").read_text("utf-8"))["Z"], 3)
        # 别的集合不碰
        self.assertIn("Z3", self.docs("decisions"))
        self.assertIn("status", self.docs("meta"))
        # 再跑一次不变
        before = {p.name: p.stat().st_mtime_ns for p in (self.data / "items").iterdir()}
        self.ok(run_tool(self.root, "待审导出.py"))
        self.assertEqual(sorted(self.docs("items")), ["H1", "Q1", "T1", "Z3"])
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in (self.data / "items").iterdir()}, before)

    def test_reject(self):
        self.ok(run_tool(self.root, "待审导出.py"))
        self.ok(run_tool(self.root, "待审导出.py", "拒", "H1", "-m", "不想聊"))
        self.assertNotIn("H1", self.docs("items"))
        rej = (self.root / "_系统/待审/不再提.jsonl").read_text("utf-8")
        self.assertIn('"id": "H1"', rej)
        self.assertIn("不想聊", rej)
        self.assertNotEqual(run_tool(self.root, "待审导出.py", "拒", "H99").returncode, 0)

    def test_todos(self):
        self.ok(run_tool(self.root, "待办导出.py"))
        todos = self.docs("todos")
        self.assertNotIn("todo-old", todos)
        by = {t["title"]: t for t in todos.values()}
        self.assertEqual({k: v["cat"] for k, v in by.items()},
                         {"把上周的录音整理完": "claude", "给老师回邮件": "mine", "设计一下个人网站首页": "design",
                          "想清楚要不要读研": "long", "交作业": "done"})
        self.assertTrue(by["给老师回邮件"]["urgent"])
        self.assertEqual(by["给老师回邮件"]["note"], "今天之内")
        tid = "todo-" + hashlib.sha1("交作业".encode()).hexdigest()[:10]
        self.assertEqual(by["交作业"]["id"], tid)
        self.assertIn(tid, todos)

    def test_thinking(self):
        self.ok(run_tool(self.root, "思考导出.py"))
        th = self.docs("thinking")
        self.assertEqual(sorted(th), ["graph", "p0001", "p0002", "p0003", "p0004"])
        g = th["graph"]
        self.assertEqual([(t["name"], t["root"], t["short"]) for t in g["topics"]], [("职业选择", "p0001", "读研"), ("学习方法", "p0003", "学得快")])
        self.assertEqual(g["nodes"]["p0002"]["parent"], "p0001")
        self.assertEqual(g["related"], [{"a": "p0002", "b": "p0004", "why": "都在问值不值得花时间", "type": "同一种追问"}])
        p2 = th["p0002"]
        self.assertEqual(p2["voices"][0]["who"], "张老师")
        self.assertEqual(p2["voices"][0]["items"][0]["quote"], "读研最值钱的是那几年被逼着做研究的训练。")
        self.assertEqual(p2["timeline"][0]["view"], "训练可以在工作里拿到")
        self.assertEqual(p2["file"], "我的思考/职业选择/读研能换来什么.md")
        mind = self.root / "我的思考"
        self.assertIn("[[要不要读研]]", (mind / "我的思考 总览.md").read_text("utf-8"))
        canvas = json.loads((mind / "职业选择/职业选择 思维导图.canvas").read_text("utf-8"))
        self.assertEqual(len(canvas["nodes"]), 2)
        self.assertIn("_系统/数据/thinking", (mind / "我的思考 关系图.thinkmap").read_text("utf-8"))
        page = (mind / "职业选择/读研能换来什么.md").read_text("utf-8")
        self.assertIn("## 连着\n\n- 上一层：[[要不要读研]]\n- 相关：[[为什么费曼学习法有效]]（同一种追问：都在问值不值得花时间）\n", page)
        self.assertFalse((TOOLS / "__pycache__").exists())
        # 再跑一次，问题页末尾的「连着」不会叠出两份
        self.ok(run_tool(self.root, "思考导出.py"))
        self.assertEqual((mind / "职业选择/读研能换来什么.md").read_text("utf-8").count("## 连着"), 1)

    def test_server_reads_exported_docs(self):
        for s in ("待审导出.py", "待办导出.py", "思考导出.py"):
            self.ok(run_tool(self.root, s))
        srv = Running(self.root)
        try:
            ids = lambda col: sorted(d["id"] for d in srv.json("GET", "/api/" + col)[1]["docs"])
            self.assertEqual(ids("items"), ["H1", "Q1", "T1", "Z3"])
            self.assertEqual(ids("thinking"), ["graph", "p0001", "p0002", "p0003", "p0004"])
            self.assertEqual(len(ids("todos")), 5)
        finally:
            srv.close()

    def test_same_file_naming_everywhere(self):
        tricky = ["a.b/中 %", "say-2026-12-11", "G-batch", "..", "x~y"]
        want = [S.encode_id(i) + ".json" for i in tricky]
        for script in ("待审导出.py", "待办导出.py", "思考导出.py"):
            mod = load(TOOLS / script, "t_" + hashlib.md5(script.encode()).hexdigest())
            self.assertEqual([mod._fname(i) for i in tricky], want, script)
        dec = load(TOOLS / "决定.py", "t_decide")
        self.assertEqual([os.path.basename(dec._path("decisions", i)) for i in tricky], want)


class DecideTest(TempVault):
    def setUp(self):
        super().setUp()
        def put(col, i, obj):
            S.write_doc(self.root, col, i, obj)
        put("items", "Z3", {"section": "做法候选", "title": "交付前先自己用一遍"})
        put("todos", "todo-1", {"title": "给老师回邮件"})
        put("thinking", "graph", {"nodes": {"p0001": {"title": "要不要读研"}}})
        sub = {"submitted": True, "applied": False, "submitted_at": "2026-12-11T07:30:00.000Z"}
        put("decisions", "Z3", dict(sub, kind="item", decision="对，照这样写进去", comment="改一下措辞"))
        put("decisions", "todo-1", dict(sub, kind="todo", done=True))
        put("decisions", "say-2026-12-10", dict(sub, kind="say", date="2026-12-10", text="今天挺好"))
        put("decisions", "say-p0001", dict(sub, kind="say", qid="p0001", text="先工作"))
        put("decisions", "G-batch-2026-12-10", dict(sub, kind="views", done=True, ids=["G1", "G2"]))
        put("decisions", "G1", dict(sub, kind="item", decision="有必要，存下来"))
        put("decisions", "Q1", {"kind": "item", "comment": "草稿", "submitted": False})
        put("decisions", "Z1", dict(sub, kind="item", applied=True, applied_note="办完了"))

    def test_list(self):
        r = run_tool(self.root, "决定.py", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn("已提交、还没处理的决定 6 条", out)
        self.assertIn("[Z3] 做法候选 · 交付前先自己用一遍\n  选了：对，照这样写进去\n  意见：改一下措辞", out)
        self.assertIn("[todo-1] 待办 · 给老师回邮件\n  点了「做完了」", out)
        self.assertIn("[say-2026-12-10] 这天你怎么看 · 2026-12-10\n  说的：今天挺好", out)
        self.assertIn("[say-p0001] 问题页上的看法 · p0001 要不要读研", out)
        self.assertIn("点了「有必要」的：G1", out)
        self.assertIn("没点的（都不存）：G2", out)
        self.assertNotIn("[Q1]", out)
        self.assertNotIn("[Z1]", out)
        rows = json.loads(run_tool(self.root, "决定.py", "list", "--json").stdout)
        self.assertEqual(sorted(x["id"] for x in rows), sorted(["Z3", "todo-1", "say-2026-12-10", "say-p0001", "G-batch-2026-12-10", "G1"]))

    def test_done(self):
        r = run_tool(self.root, "决定.py", "done", "Z3", "已写进做法库")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = S.read_doc(self.root, "decisions", "Z3")
        self.assertEqual((d["applied"], d["applied_note"], d["comment"]), (True, "已写进做法库", "改一下措辞"))
        self.assertIsNotNone(datetime.datetime.fromisoformat(d["applied_at"]).tzinfo)
        self.assertNotIn("[Z3]", run_tool(self.root, "决定.py", "list").stdout)
        self.assertNotEqual(run_tool(self.root, "决定.py", "done", "NOPE", "x").returncode, 0)
        self.assertNotEqual(run_tool(self.root, "决定.py", "done", "Z3").returncode, 0)

    def test_meta_and_day(self):
        self.assertEqual(run_tool(self.root, "决定.py", "meta", "整理完了").returncode, 0)
        m = S.read_doc(self.root, "meta", "status")
        self.assertRegex(m["generated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertEqual(m["note"], "整理完了")
        day = {"did": [{"text": "开了组会", "kind": "录音"}], "talks": [{"title": "组会", "kind": "录音", "points": ["定了分工"], "open": []}]}
        f = self.root / "day.json"
        f.write_text(json.dumps(day, ensure_ascii=False), "utf-8")
        self.assertEqual(run_tool(self.root, "决定.py", "day", "2026-12-11", str(f)).returncode, 0)
        self.assertEqual(S.read_doc(self.root, "days", "2026-12-11"), dict(day, date="2026-12-11"))
        r = run_tool(self.root, "决定.py", "day", "2026-12-12", "-", stdin=json.dumps({"did": []}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(S.read_doc(self.root, "days", "2026-12-12"), {"did": [], "date": "2026-12-12"})
        self.assertNotEqual(run_tool(self.root, "决定.py", "day", "2026-13-01", str(f)).returncode, 0)
        self.assertNotEqual(run_tool(self.root, "决定.py", "day", "12-11", str(f)).returncode, 0)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CliTest(TempVault):
    def test_server_starts_from_command_line(self):
        port = free_port()
        env = dict(os.environ, VAULT=str(self.root))
        p = subprocess.Popen([sys.executable, str(DASH / "server.py"), "--port", str(port)], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            lines = []
            deadline = time.time() + 60  # CI 机器上首次启动可能要十几秒
            while time.time() < deadline:
                line = p.stdout.readline()
                if not line:
                    break
                lines.append(line)
                if "Ctrl+C" in line:
                    break
            out = "".join(lines)
            self.assertIn(f"http://127.0.0.1:{port}/", out)
            self.assertNotIn("?t=", out)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/api/config")
            self.assertEqual(c.getresponse().status, 200)
            c.close()
        finally:
            p.terminate()
            p.wait(timeout=10)
            p.stdout.close()
            p.stderr.close()
        self.assertFalse((self.root / "_系统/数据/.token").exists())


SHIM_HARNESS = r"""
globalThis.window = globalThis;
globalThis.document = {hidden:false, addEventListener(){}};
const realFetch = globalThis.fetch;
globalThis.fetch = (u, o) => realFetch(process.env.BASE + u, o);
require(process.env.SHIM);
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const db = await window.claude.use("db");
  const out = {db: !!db, dict: await window.claude.use("dictation")};
  if(!db){ console.log(JSON.stringify(out)); process.exit(0); }
  const calls = [];
  const unsub = db.collection("decisions").limit(1000).onSnapshot(s => calls.push(s.docs.map(d => [d.id, d.data()])), () => calls.push("err"));
  await sleep(300);
  await db.collection("decisions").doc("Z1").set({a:1, b:1});
  await sleep(300);
  await db.collection("decisions").doc("Z1").update({b:2});
  await sleep(300);
  const n = calls.length;
  await sleep(3600);
  out.noChange = calls.length === n;
  out.last = calls[calls.length - 1];
  out.calls = calls.length;
  const g = await db.collection("decisions").doc("Z1").get();
  out.get = [g.exists, g.data()];
  out.miss = (await db.collection("decisions").doc("nope").get()).exists;
  unsub();
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.log(JSON.stringify({error:String(e)})); process.exit(1); });
"""


@unittest.skipUnless(shutil.which("node"), "没有 node，跳过 shim.js 的测试")
class ShimTest(TempVault):
    def run_harness(self, base):
        h = Path(self.tmp.name) / "harness.cjs"
        h.write_text(SHIM_HARNESS, "utf-8")
        env = dict(os.environ, BASE=base, SHIM=str(DASH / "shim.js"))
        r = subprocess.run(["node", str(h)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_db_like_original(self):
        s = Running(self.root)
        try:
            out = self.run_harness(f"http://127.0.0.1:{s.port}/")
        finally:
            s.close()
        self.assertTrue(out["db"])
        self.assertIsNone(out["dict"])  # node 里没有语音识别
        self.assertEqual(out["last"], [["Z1", {"a": 1, "b": 2}]])
        self.assertTrue(out["noChange"])
        self.assertGreaterEqual(out["calls"], 2)
        self.assertEqual(out["get"], [True, {"a": 1, "b": 2}])
        self.assertFalse(out["miss"])

    def test_no_server_gives_null(self):
        out = self.run_harness(f"http://127.0.0.1:{free_port()}/")
        self.assertFalse(out["db"])


class PageTest(unittest.TestCase):
    def test_no_personal_leftovers(self):
        for f in (DASH / "index.html", DASH / "upload.html", DASH / "shim.js", VAULT / ".obsidian/plugins/thinking-map/main.js",
                  *TOOLS.glob("*.py")):
            text = f.read_text("utf-8")
            for word in ("claude.ai", "~/个人", "推送", "Asia/Shanghai", "0:45"):
                self.assertNotIn(word, text, f"{f.name} 里还有「{word}」")
        index = (DASH / "index.html").read_text("utf-8")
        self.assertNotIn("Claude", index)
        self.assertIn('<script src="shim.js"></script>', index)
        self.assertIn('href="upload"', index)

    def test_upload_page(self):
        page = (DASH / "upload.html").read_text("utf-8")
        for word in ("录一段", "选文件上传", "记一句话", "最近上传的", "api/upload", "api/note", "MediaRecorder"):
            self.assertIn(word, page)

    def test_plugin(self):
        main = (VAULT / ".obsidian/plugins/thinking-map/main.js").read_text("utf-8")
        self.assertIn('const DIR = "_系统/数据/thinking";', main)
        self.assertEqual(json.loads((VAULT / ".obsidian/community-plugins.json").read_text("utf-8")), ["thinking-map"])
        manifest = json.loads((VAULT / ".obsidian/plugins/thinking-map/manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["id"], "thinking-map")
        self.assertTrue((VAULT / ".obsidian/plugins/thinking-map/d3.min.js").is_file())


if __name__ == "__main__":
    unittest.main()
