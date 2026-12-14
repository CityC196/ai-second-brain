"""核心脚本的测试：快照、智能体守卫、每日整理的分拣和补跑日期、安装配置。

用一个临时目录当知识库（从 vault/ 复制），用假智能体代替真的 AI 命令行，不碰本机真实的库和计划任务。
运行：python3 -m unittest discover -s tests
"""
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FAKE = REPO / "tests/fixtures/fake_agent.py"
HAS_GIT = shutil.which("git") is not None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = self.tmp / "库"
        shutil.copytree(REPO / "vault", self.vault, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        self.plan = self.tmp / "plan.json"
        cfg = (self.vault / "_系统/配置.模板.toml").read_text(encoding="utf-8")
        cfg = cfg.replace('cli = "claude"', 'cli = "custom"')
        cfg = cfg.replace("custom_command = []", f"custom_command = [{json.dumps(sys.executable)}, {json.dumps(str(FAKE))}, \"{{prompt}}\"]")
        cfg = cfg.replace('dir = ""', f"dir = {json.dumps(str(self.tmp / 'history.git'))}")
        (self.vault / "_系统/配置.toml").write_text(cfg, encoding="utf-8")
        os.environ["VAULT"] = str(self.vault)
        os.environ["FAKE_PLAN"] = str(self.plan)
        tools = str(self.vault / "_系统/工具")
        sys.path.insert(0, tools)
        for m in ["公共", "快照", "智能体", "每日整理"]:
            sys.modules.pop(m, None)
        self.addCleanup(lambda: sys.path.remove(tools))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def set_plan(self, **plan):
        self.plan.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    def mod(self, name):
        return importlib.import_module(name)


class TestConfig(Base):
    def test_defaults_and_file(self):
        c = self.mod("公共").config()
        self.assertEqual(c["agent"]["cli"], "custom")
        self.assertEqual(c["schedule"]["daily"], "00:30")
        self.assertEqual(c["dashboard"]["port"], 8765)

    def test_week_dir(self):
        g = self.mod("公共")
        self.assertTrue(g.week_dir(dt.date(2026, 12, 11)).as_posix().endswith("每周/2026-12-07_12-13"))


@unittest.skipUnless(HAS_GIT, "没装 git")
class TestSnapshot(Base):
    def test_commit_and_noop(self):
        s = self.mod("快照")
        h1 = s.commit("一")
        self.assertTrue(h1)
        self.assertEqual(s.commit("二"), h1)  # 没改动不提交
        (self.vault / "每周/新.md").write_text("x", encoding="utf-8")
        (self.vault / "录音收件箱/a.m4a").write_bytes(b"\0" * 10)
        h2 = s.commit("三")
        self.assertNotEqual(h1, h2)
        files = s.g("show", "--name-only", "--format=", "HEAD").stdout
        self.assertIn("每周/新.md", files)
        self.assertNotIn("a.m4a", files)  # 音频不进历史


class TestAgentGuard(Base):
    def test_allowed_write_and_marker(self):
        self.set_plan(write={"每周/2026-12-07_12-13/记录.md": "好"}, print="DONE: 写了一篇")
        code, mark = self.mod("智能体").run_task("录音整理", {"文字稿": "_系统/录音/文字稿/x.md"})
        self.assertEqual((code, mark), (0, "DONE: 写了一篇"))
        self.assertTrue((self.vault / "每周/2026-12-07_12-13/记录.md").exists())
        prompt = (self.vault / "_系统/缓存/fake_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("_系统/录音/文字稿/x.md", prompt)
        self.assertNotIn("{文字稿}", prompt)

    @unittest.skipUnless(HAS_GIT, "没装 git")
    def test_out_of_bounds_reverted(self):
        original = (self.vault / "AGENTS.md").read_text(encoding="utf-8")
        self.set_plan(write={"AGENTS.md": "被改了", "我的思考/越界.md": "x", "每周/ok.md": "ok"})
        code, _ = self.mod("智能体").run_task("录音整理", {"文字稿": "x"})
        self.assertEqual(code, 0)
        self.assertEqual((self.vault / "AGENTS.md").read_text(encoding="utf-8"), original)
        self.assertFalse((self.vault / "我的思考/越界.md").exists())
        self.assertTrue(list((self.vault / "_系统/缓存/越界").rglob("越界.md")))
        self.assertTrue((self.vault / "每周/ok.md").exists())
        self.assertIn("【越界】", (self.vault / "_系统/日志.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(HAS_GIT, "没装 git")
    def test_deny_inside_allowed_dir(self):
        todo = self.vault / "每周/待办清单.md"
        original = todo.read_text(encoding="utf-8")
        self.set_plan(write={"每周/待办清单.md": "被改了", "每周/ok.md": "ok"})
        self.mod("智能体").run_task("录音整理", {"文字稿": "x"})
        self.assertEqual(todo.read_text(encoding="utf-8"), original)
        self.assertTrue((self.vault / "每周/ok.md").exists())

    def test_failed_and_not_ready(self):
        self.set_plan(print="NOT_READY")
        self.assertEqual(self.mod("智能体").run_task("录音整理", {})[0], 3)
        self.set_plan(print="随便说了点什么")
        code, mark = self.mod("智能体").run_task("录音整理", {})
        self.assertEqual(code, 1)
        self.assertIn("没有结束标记", mark)

    def test_missing_cli(self):
        cfg = self.vault / "_系统/配置.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('cli = "custom"', 'cli = "claude"'), encoding="utf-8")
        a = self.mod("智能体")
        a.find_bin = lambda name: None
        a.CLIS["claude"]["bin"] = "这个命令不存在-xyz"
        code, mark = a.run_task("录音整理", {})
        self.assertEqual(code, 1)
        self.assertIn("找不到", mark)

    def test_build_commands(self):
        a = self.mod("智能体")
        cfg = {"agent": {"cli": "codex", "model": "", "light_model": "", "extra_args": []}}
        cmd = a.build(cfg, "做事", {})
        self.assertNotIn("-m", cmd)  # 没配模型就不传
        self.assertIn("做事", cmd)
        cfg["agent"].update(cli="claude", model="sonnet")
        cmd = a.build(cfg, "做事", {"允许写": ["每周/"]})
        self.assertIn("sonnet", cmd)
        self.assertTrue(any(c.startswith("Edit(//") and c.endswith("/每周/**)") for c in cmd))


class TestDaily(Base):
    def test_sort_moves_audio_and_calls_agent(self):
        (self.vault / "会议.m4a").write_bytes(b"\0" * 10)
        (self.vault / "一篇文章.txt").write_text("https://example.com", encoding="utf-8")
        self.set_plan(move=[["一篇文章.txt", "阅读/一篇文章.txt"]], print="DONE: 归位 1 个，留在原处 0 个")
        d = self.mod("每日整理")
        out = d.stage_sort(self.mod("公共").config())
        self.assertTrue((self.vault / "录音收件箱/会议.m4a").exists())
        self.assertTrue((self.vault / "阅读/一篇文章.txt").exists())
        self.assertIn("归位 1 个", out)
        prompt = (self.vault / "_系统/缓存/fake_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("一篇文章.txt", prompt)

    def test_fixed_entries_not_sorted(self):
        d = self.mod("每日整理")
        names = {p.name for p in d.loose_items(self.mod("公共").config())}
        self.assertFalse(names & {"AGENTS.md", "每周", "_系统", "我的规则.md"})

    def test_pending_days(self):
        d = self.mod("每日整理")
        y = dt.date.today() - dt.timedelta(days=1)
        self.assertEqual(d.pending_days(False), [y])
        with open(self.vault / "_系统/日志.md", "a", encoding="utf-8") as f:
            f.write(f"- x {d.MARK}{dt.date.today() - dt.timedelta(days=4)}。\n")
        self.assertEqual(len(d.pending_days(False)), 3)
        self.assertEqual(d.pending_days(True)[-1], dt.date.today())

    def test_recordings_stage_marks_done(self):
        folder = self.vault / "_系统/录音/文字稿"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "2026-12-01 1430 组会.md").write_text("[00:00] 说话人1：你好", encoding="utf-8")
        self.set_plan(write={"每周/2026-11-30_12-06/2026-12-01 录音：组会.md": "x"}, print="DONE: 2026-12-01 录音：组会.md")
        d = self.mod("每日整理")
        self.assertIn("1/1", d.stage_recordings({}))
        done = json.loads((self.vault / "_系统/录音/已整理.json").read_text(encoding="utf-8"))
        self.assertEqual(done["2026-12-01 1430 组会.md"]["状态"], "done")
        self.assertIn("0/0", d.stage_recordings({}))  # 第二次不再整理


class TestUpgrade(Base):
    def test_upgrade_replaces_framework_keeps_notes(self):
        up = self.mod("升级")
        sys.modules.pop("升级", None)
        up = self.mod("升级")
        # 装好时记下框架清单；用户改了一份规则、写了一篇笔记
        up.MANIFEST.write_text(json.dumps({k: up.sha(p) for k, p in up.files_under(self.vault).items()}), encoding="utf-8")
        rule = self.vault / "_系统/规则/随记.md"
        rule.write_text(rule.read_text(encoding="utf-8") + "\n我自己加的一行\n", encoding="utf-8")
        (self.vault / "每周/我的笔记.md").write_text("别动我", encoding="utf-8")
        # 新版框架：改了一份规则、加了一个脚本
        new = self.tmp / "新版"
        shutil.copytree(REPO / "vault", new, ignore=shutil.ignore_patterns("__pycache__"))
        (new / "_系统/规则/周报.md").write_text("新版周报规则", encoding="utf-8")
        (new / "_系统/工具/新脚本.py").write_text("print(1)", encoding="utf-8")
        add, change, remove, mine = up.plan(new)
        self.assertIn("_系统/工具/新脚本.py", add)
        self.assertIn("_系统/规则/周报.md", change)
        self.assertIn("_系统/规则/随记.md", mine)
        up.fetch = lambda: new
        sys.argv = ["升级.py", "--是"]
        self.assertEqual(up.main(), 0)
        self.assertEqual((self.vault / "_系统/规则/周报.md").read_text(encoding="utf-8"), "新版周报规则")
        self.assertTrue((self.vault / "_系统/规则/随记.我改过的.md").exists())
        self.assertEqual((self.vault / "每周/我的笔记.md").read_text(encoding="utf-8"), "别动我")


class TestInstall(Base):
    def test_set_config_keeps_comments(self):
        sys.modules.pop("安装", None)
        ins = self.mod("安装")
        ins.set_config({"称呼": "小王", "智能体": "codex", "每日": "01:15", "手机访问": "是"})
        text = (self.vault / "_系统/配置.toml").read_text(encoding="utf-8")
        self.assertIn('name = "小王"', text)
        self.assertIn('cli = "codex"', text)
        self.assertIn('daily = "01:15"', text)
        self.assertIn("lan = true", text)
        self.assertIn("# 无人值守时用哪个命令行工具", text)
        c = self.mod("公共").config()
        self.assertEqual(c["agent"]["cli"], "codex")

    def test_check_runs(self):
        r = subprocess.run([sys.executable, str(self.vault / "_系统/工具/安装.py"), "检查"], capture_output=True, text=True,
                           env={**os.environ, "VAULT": str(self.vault)}, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AI 命令行工具", r.stdout)

    def test_install_doc_agent_names_valid(self):
        """INSTALL.md 让智能体自己填的 --智能体 值，每日整理和体检都得认得。"""
        import re
        doc = (REPO / "INSTALL.md").read_text(encoding="utf-8")
        names = set(re.findall(r"\| `([a-z]+)` \|", doc))
        self.assertGreaterEqual(len(names), 8)
        clis = set(self.mod("智能体").CLIS)
        sys.modules.pop("安装", None)
        checked = set(self.mod("安装").AGENTS)
        self.assertLessEqual(names, clis)
        self.assertLessEqual(names, checked)

    def test_mirror_auto(self):
        sys.modules.pop("安装", None)
        ins = self.mod("安装")
        ins.reachable = lambda url: "huggingface" not in url
        self.assertTrue(ins.want_mirror("自动"))
        ins.reachable = lambda url: True
        self.assertFalse(ins.want_mirror("自动"))
        self.assertTrue(ins.want_mirror("是"))
        self.assertFalse(ins.want_mirror("否"))

if __name__ == "__main__":
    unittest.main()
