"""录音转写模块的测试：渲染、合并、编号、文件名认日期、去重、现成文字稿解析、iCloud 占位、--file、失败计数、引擎的纯函数。

不装任何重依赖：用临时目录当知识库，用假引擎代替真的模型（ASR_RUN_DIRECT=1 让总控直接用当前 Python 跑引擎），
测试音频是标准库 wave 写的 16kHz 单声道 wav（总控对这种 wav 不调 ffmpeg）。
运行：python3 -m unittest tests.test_asr
"""
import datetime as dt
import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC_REC = REPO / "vault/_系统/录音"

FAKE_ENGINE = r'''
import json, os, sys
mode = os.environ.get("FAKE_ASR", "ok")
if os.environ.get("FAKE_ENV_OUT"):
    with open(os.environ["FAKE_ENV_OUT"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"spk": os.environ.get("ASR_SPK"), "lang": os.environ.get("ASR_LANGUAGE")}) + "\n")
if sys.argv[1:2] == ["--自检"]:
    print("假引擎能用")
    sys.exit(11 if mode == "env" else 0)
if mode == "file":
    print("错误：这个文件坏了", file=sys.stderr); sys.exit(10)
if mode == "env":
    print("错误：没装好", file=sys.stderr); sys.exit(11)
segs = [] if mode == "empty" else [
    {"start": 0.0, "end": 2.0, "speaker": 7, "text": "大家好。"},
    {"start": 2.5, "end": 4.0, "speaker": 7, "text": "开始吧。"},
    {"start": 5.0, "end": 8.0, "speaker": 3, "text": "好的。"}]
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump({"engine": {"name": "fake"}, "segments": segs}, f, ensure_ascii=False)
'''


def make_wav(path: Path, seconds: float, freq: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(16000 * seconds)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        if freq:
            import math
            w.writeframes(b"".join(int(3000 * math.sin(2 * math.pi * freq * i / 16000)).to_bytes(2, "little", signed=True)
                                   for i in range(n)))
        else:
            w.writeframes(b"\x00\x00" * n)
    return path


def age(path: Path, seconds: float = 300) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def load_engine(name: str):
    spec = importlib.util.spec_from_file_location(f"eng_{abs(hash(name))}", SRC_REC / "引擎" / f"{name}_引擎.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = self.tmp / "库"
        (self.vault / "_系统/工具").mkdir(parents=True)
        shutil.copy2(REPO / "vault/_系统/工具/公共.py", self.vault / "_系统/工具/公共.py")
        shutil.copytree(SRC_REC, self.vault / "_系统/录音", ignore=shutil.ignore_patterns("__pycache__", "文字稿", "音频", "失败", "已转写.json"))
        (self.vault / "_系统/录音/引擎/fake_引擎.py").write_text(FAKE_ENGINE, encoding="utf-8")
        self.inbox = self.vault / "录音收件箱"
        self.inbox.mkdir()
        self.script = self.vault / "_系统/录音/转写.py"
        self.env = {**os.environ, "VAULT": str(self.vault), "ASR_RUN_DIRECT": "1", "PYTHONIOENCODING": "utf-8"}
        self.env.pop("FAKE_ASR", None)
        os.environ["VAULT"] = str(self.vault)
        for d in (self.vault / "_系统/工具", self.vault / "_系统/录音"):
            sys.path.insert(0, str(d))
            self.addCleanup(sys.path.remove, str(d))
        for m in ("公共", "转写"):
            sys.modules.pop(m, None)
        self.t = importlib.import_module("转写")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def cli(self, *args, **env):
        r = subprocess.run([sys.executable, str(self.script), *args], capture_output=True, text=True, encoding="utf-8",
                           env={**self.env, **env}, cwd=self.vault, timeout=120)
        lines = [x for x in r.stdout.splitlines() if x.strip()]
        return r.returncode, (lines[-1] if lines else ""), r.stdout + r.stderr

    def state(self):
        return json.loads((self.vault / "_系统/录音/已转写.json").read_text(encoding="utf-8"))

    def transcripts(self):
        return sorted((self.vault / "_系统/录音/文字稿").glob("*.md"))


class TestRender(Base):
    def test_numbering_merge_and_format(self):
        segs = [
            {"start": 0.0, "end": 2.0, "speaker": 5, "text": "大家好。"},
            {"start": 2.2, "end": 4.0, "speaker": 5, "text": "开始吧。"},
            {"start": 4.5, "end": 6.0, "speaker": 0, "text": "好的"},
            {"start": 6.5, "end": 7.0, "speaker": 5, "text": "  "},
            {"start": 3700.0, "end": 3702.0, "speaker": 0, "text": "一小时后"},
        ]
        lines, ids = self.t.render(segs)
        self.assertEqual(lines, ["[00:00] 说话人1：大家好。开始吧。", "[00:04] 说话人2：好的", "[01:01:40] 说话人2：一小时后"])
        self.assertEqual(ids, {"5": 1, "0": 2})

    def test_line_capped_at_about_60s(self):
        segs = [{"start": i * 10.0, "end": i * 10.0 + 9, "speaker": 1, "text": f"第{i}句。"} for i in range(10)]
        lines, _ = self.t.render(segs)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[00:00] 说话人1：第0句。") and lines[1].startswith("[01:00] 说话人1：第6句。"))

    def test_no_speaker_no_time_and_spacing(self):
        lines, ids = self.t.render([{"start": None, "speaker": None, "text": "第一段"}, {"start": None, "speaker": None, "text": "第二段"}])
        self.assertEqual(lines, ["说话人1：第一段", "说话人1：第二段"])
        lines, _ = self.t.render([{"start": 0, "end": 1, "speaker": None, "text": "Hello world."},
                                  {"start": 1, "end": 2, "speaker": None, "text": "Next one"},
                                  {"start": 2, "end": 3, "speaker": None, "text": "，然后中文"}])
        self.assertEqual(lines, ["[00:00] 说话人1：Hello world. Next one，然后中文"])

    def test_write_transcript_header(self):
        p = self.tmp / "x.md"
        self.t.write_transcript(p, name="a.m4a", day=dt.date(2026, 12, 1), duration=4350.4, source="本地转写（funasr）",
                                segments=[{"start": 1, "end": 2, "speaker": "张三", "text": "嗯"},
                                          {"start": 3, "end": 4, "speaker": "李四", "text": "好"}])
        text = p.read_text(encoding="utf-8")
        self.assertIn("录音: a.m4a\n日期: 2026-12-01\n时长: 01:12:30\n来源: 本地转写（funasr）\n说话人: 2\n", text)
        self.assertIn("原稿说话人: 说话人1 = 张三，说话人2 = 李四", text)
        self.assertTrue(text.rstrip().endswith("[00:03] 说话人2：好"))


class TestNames(Base):
    def test_parse_name(self):
        t = self.t
        self.assertEqual(t.parse_name("2026-12-01 1430 组会"), (dt.date(2026, 12, 1), dt.time(14, 30), "组会"))
        self.assertEqual(t.parse_name("20261201 143000-ABCD1234"), (dt.date(2026, 12, 1), dt.time(14, 30), ""))
        self.assertEqual(t.parse_name("录音 2026.12.01 14-30-05"), (dt.date(2026, 12, 1), dt.time(14, 30, 5), "录音"))
        self.assertEqual(t.parse_name("2026年12月1日 下午2点30分 讲座"), (dt.date(2026, 12, 1), dt.time(14, 30), "讲座"))
        self.assertEqual(t.parse_name("Recording_20261201_093005"), (dt.date(2026, 12, 1), dt.time(9, 30, 5), "Recording"))
        self.assertEqual(t.parse_name("2026-12-01 组会"), (dt.date(2026, 12, 1), None, "组会"))
        self.assertEqual(t.parse_name("新录音 3"), (None, None, "新录音 3"))
        self.assertEqual(t.parse_name("2026-13-45 坏日期")[0], None)

    def test_pick_time_order(self):
        meta = dt.datetime(2026, 12, 1, 9, 15)
        mtime = dt.datetime(2026, 12, 3, 22, 0)
        self.assertEqual(self.t.pick_time("2026-12-01 组会", meta, mtime), (dt.date(2026, 12, 1), dt.time(9, 15), "组会"))
        self.assertEqual(self.t.pick_time("2026-12-02 组会", meta, mtime), (dt.date(2026, 12, 2), None, "组会"))
        self.assertEqual(self.t.pick_time("新录音", meta, mtime), (dt.date(2026, 12, 1), dt.time(9, 15), "新录音"))
        self.assertEqual(self.t.pick_time("新录音", None, mtime), (dt.date(2026, 12, 3), dt.time(22, 0), "新录音"))
        self.assertEqual(self.t.out_stem(dt.date(2026, 12, 2), None, "组会"), "2026-12-02 组会")
        self.assertEqual(self.t.out_stem(dt.date(2026, 12, 2), dt.time(8, 5), 'a:b?'), "2026-12-02 0805 a_b_")

    def test_meta_time(self):
        log = "Input #0\n  Metadata:\n    creation_time   : 2026-12-01T06:30:00.000000Z\n"
        want = dt.datetime(2026, 12, 1, 6, 30, tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(self.t.meta_time(log), want)
        apple = log + "    com.apple.quicktime.creationdate: 2026-12-01T14:30:00+0800\n"
        want = dt.datetime(2026, 12, 1, 14, 30, tzinfo=dt.timezone(dt.timedelta(hours=8))).astimezone().replace(tzinfo=None)
        self.assertEqual(self.t.meta_time(apple), want)
        self.assertIsNone(self.t.meta_time("    creation_time   : 1970-01-01T00:00:00.000000Z\n"))


class TestImport(Base):
    def write(self, name, text, encoding="utf-8"):
        p = self.tmp / name
        p.write_bytes(text.encode(encoding))
        return p

    def test_srt_with_speakers(self):
        p = self.write("会.srt", "1\n00:00:01,000 --> 00:00:03,500\n说话人1：大家好\n\n2\n00:00:04,000 --> 00:00:06,000\n"
                                "说话人2：你好\n\n3\n00:00:06,500 --> 00:00:08,000\n说话人2：开始吧\n\n4\n00:01:10,000 --> 00:01:12,000\n"
                                "注意：这一句不是说话人\n")
        segs, source, dur = self.t.import_transcript(p)
        lines, _ = self.t.render(segs)
        self.assertEqual(lines, ["[00:01] 说话人1：大家好", "[00:04] 说话人2：你好 开始吧", "[01:10] 说话人3：注意：这一句不是说话人"])
        self.assertEqual(dur, 72.0)
        self.assertIn("srt", source)

    def test_vtt_voice_tags(self):
        p = self.write("x.vtt", "WEBVTT\n\nNOTE 备注\n\n00:01.000 --> 00:02.500 align:start\n<v Speaker 1>Hello <i>there</i>\n\n"
                                "00:03.000 --> 00:04.000\n<v Speaker 2>Hi\n")
        lines, _ = self.t.render(self.t.import_transcript(p)[0])
        self.assertEqual(lines, ["[00:01] 说话人1：Hello there", "[00:03] 说话人2：Hi"])

    def test_feishu_style_txt(self):
        p = self.write("2026-12-01 组会 妙记.txt", "组会 2026年12月1日\n关键词：基线、实验\n\n张三 00:00\n大家好，开始吧。\n\n"
                                                  "李四 00:15\n我先说。\n这周做完了。\n\n张三 01:02\n好的。\n")
        segs, source, _ = self.t.import_transcript(p)
        lines, ids = self.t.render(segs)
        self.assertEqual(lines, ["[00:00] 说话人1：大家好，开始吧。", "[00:15] 说话人2：我先说。 这周做完了。", "[01:02] 说话人1：好的。"])
        self.assertIn("飞书妙记", source)
        self.assertEqual(ids, {"张三": 1, "李四": 2})

    def test_inline_and_gbk(self):
        p = self.write("听悟转写.txt", "[00:05] 发言人1：第一句\n[00:09] 发言人2：第二句\n[01:00:01] 发言人1：很晚了\n", "gb18030")
        lines, _ = self.t.render(self.t.import_transcript(p)[0])
        self.assertEqual(lines, ["[00:05] 说话人1：第一句", "[00:09] 说话人2：第二句", "[01:00:01] 说话人1：很晚了"])

    def test_unrecognized_falls_back_to_one_speaker(self):
        p = self.write("讲座转写.txt", "今天讲三点。\n第一点：要早睡。\n\n第二点是多运动。\n")
        lines, _ = self.t.render(self.t.import_transcript(p)[0])
        self.assertEqual(lines, ["说话人1：今天讲三点。", "说话人1：第一点：要早睡。", "说话人1：第二点是多运动。"])

    def test_docx(self):
        p = self.tmp / "闪记转写.docx"
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        body = "".join(f"<w:p><w:r><w:t>{x}</w:t></w:r></w:p>" for x in ["发言人1 00:00", "早上好", "发言人2 00:07", "早"])
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {w}><w:body>{body}</w:body></w:document>')
        lines, _ = self.t.render(self.t.import_transcript(p)[0])
        self.assertEqual(lines, ["[00:00] 说话人1：早上好", "[00:07] 说话人2：早"])

    def test_is_text_transcript(self):
        self.assertTrue(self.t.is_text_transcript(Path("a.srt")))
        self.assertTrue(self.t.is_text_transcript(Path("飞书妙记.txt")))
        self.assertFalse(self.t.is_text_transcript(Path("购物清单.txt")))


class TestInbox(Base):
    def test_full_run(self):
        a = make_wav(self.inbox / "2026-12-01 1430 组会.wav", 3)
        shutil.copy2(a, self.inbox / "组会 副本.wav")  # 一模一样：去重
        age(a), age(self.inbox / "组会 副本.wav")
        (self.inbox / ".2026-12-02 讲座.m4a.icloud").write_bytes(b"x")  # iCloud 没下载
        (self.inbox / ".DS_Store").write_bytes(b"x")
        make_wav(self.inbox / "刚传的.wav", 1)  # 一分钟内还在变
        (self.inbox / "购物清单.txt").write_text("牛奶", encoding="utf-8")  # 不认识，不动
        srt = self.inbox / "2026-12-03 访谈.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
        age(srt)
        code, last, out = self.cli("--引擎", "fake")
        self.assertEqual(code, 0, out)
        self.assertEqual(last, "转写 2 段，跳过 3 段，失败 0 段（其中导入现成文字稿 1 份）")
        names = [p.name for p in self.transcripts()]
        self.assertEqual(names, ["2026-12-01 1430 组会.md", "2026-12-03 访谈.md"])
        text = (self.vault / "_系统/录音/文字稿/2026-12-01 1430 组会.md").read_text(encoding="utf-8")
        self.assertIn("录音: 2026-12-01 1430 组会.wav\n日期: 2026-12-01\n时长: 00:00:03\n", text)
        self.assertIn("[00:00] 说话人1：大家好。开始吧。\n[00:05] 说话人2：好的。", text)
        self.assertTrue((self.vault / "_系统/录音/音频/2026-12/2026-12-01 1430 组会.wav").exists())
        self.assertTrue((self.vault / "_系统/录音/音频/2026-12/2026-12-03 访谈.srt").exists())
        dups = list((self.vault / "_系统/录音/音频/重复").iterdir()) + [p for p in self.inbox.iterdir() if "副本" in p.name]
        self.assertEqual(len(dups), 1)
        left = sorted(p.name for p in self.inbox.iterdir())
        self.assertEqual(left, [".2026-12-02 讲座.m4a.icloud", ".DS_Store", "刚传的.wav", "购物清单.txt"])
        st = [v for k, v in self.state().items() if not k.startswith("_")]
        self.assertEqual(sorted(v["状态"] for v in st), ["done", "done"])
        # 再跑一次：没有新东西
        age(self.inbox / "刚传的.wav")
        code, last, _ = self.cli("--引擎", "fake")
        self.assertEqual(last, "转写 1 段，跳过 1 段，失败 0 段")

    def test_short_recording_not_diarized(self):
        envout = self.tmp / "env.jsonl"
        age(make_wav(self.inbox / "短.wav", 2))
        age(make_wav(self.inbox / "长.wav", 125, freq=440))
        self.cli("--引擎", "fake", FAKE_ENV_OUT=str(envout))
        got = sorted(json.loads(x)["spk"] for x in envout.read_text(encoding="utf-8").splitlines())
        self.assertEqual(got, ["0", "1"])

    def test_fail_count_then_move(self):
        age(make_wav(self.inbox / "坏.wav", 2))
        for i in (1, 2):
            code, last, _ = self.cli("--引擎", "fake", FAKE_ASR="file")
            self.assertNotEqual(code, 0)
            self.assertEqual(last, "转写 0 段，跳过 0 段，失败 1 段")
            self.assertTrue((self.inbox / "坏.wav").exists())
            self.assertEqual(next(iter(self.state().values()))["失败"], i)
        self.cli("--引擎", "fake", FAKE_ASR="file")
        self.assertFalse((self.inbox / "坏.wav").exists())
        self.assertTrue((self.vault / "_系统/录音/失败/坏.wav").exists())
        self.assertIn("【没跑成】", (self.vault / "_系统/日志.md").read_text(encoding="utf-8"))
        # 挪回收件箱：重新计数，这次能转
        shutil.move(self.vault / "_系统/录音/失败/坏.wav", self.inbox / "坏.wav")
        age(self.inbox / "坏.wav")
        code, last, _ = self.cli("--引擎", "fake")
        self.assertEqual((code, last), (0, "转写 1 段，跳过 0 段，失败 0 段"))

    def test_env_problem_not_counted(self):
        age(make_wav(self.inbox / "一.wav", 2))
        age(make_wav(self.inbox / "二.wav", 2, freq=300))
        code, last, _ = self.cli("--引擎", "fake", FAKE_ASR="env")
        self.assertEqual(code, 1)
        self.assertTrue(last.startswith("转写 0 段，跳过 1 段，失败 1 段（fake 引擎用不了"), last)
        self.assertFalse((self.vault / "_系统/录音/已转写.json").exists() and self.state())
        self.assertEqual(len(list(self.inbox.glob("*.wav"))), 2)

    def test_no_speech_and_redo_after_delete(self):
        w = make_wav(self.inbox / "2026-12-05 0900 静音.wav", 2)
        age(w)
        code, last, _ = self.cli("--引擎", "fake", FAKE_ASR="empty")
        self.assertEqual((code, last), (0, "转写 0 段，跳过 0 段，失败 0 段（1 段没有说话声）"))
        self.assertEqual(self.transcripts(), [])
        # 转好的文字稿被删了，同一个文件再丢进来会重新转
        age(make_wav(self.inbox / "x.wav", 2, freq=500))
        self.cli("--引擎", "fake")
        md = self.transcripts()[0]
        md.unlink()
        again = self.vault / "_系统/录音/音频" / md.stem[:7] / f"{md.stem}.wav"
        shutil.copy2(again, self.inbox / "x 又一次.wav")
        age(self.inbox / "x 又一次.wav")
        code, last, _ = self.cli("--引擎", "fake")
        self.assertEqual(last, "转写 1 段，跳过 0 段，失败 0 段")

    def test_asr_none_still_imports_transcripts(self):
        (self.vault / "_系统/配置.toml").write_text('[recording]\nasr = "none"\n', encoding="utf-8")
        age(make_wav(self.inbox / "a.wav", 1))
        srt = self.inbox / "b.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
        age(srt)
        code, last, _ = self.cli()
        self.assertEqual((code, last), (0, "转写 1 段，跳过 1 段，失败 0 段（没开转写，音频先留在收件箱；其中导入现成文字稿 1 份）"))

    def test_keep_audio_days(self):
        (self.vault / "_系统/配置.toml").write_text("[recording]\nkeep_audio_days = 30\n", encoding="utf-8")
        old = make_wav(self.vault / "_系统/录音/音频/2026-01/旧.wav", 1)
        age(old, 40 * 86400)
        new = make_wav(self.vault / "_系统/录音/音频/2026-12/新.wav", 1)
        code, last, _ = self.cli("--引擎", "fake")
        self.assertFalse(old.exists())
        self.assertFalse(old.parent.exists())
        self.assertTrue(new.exists())
        self.assertIn("按 keep_audio_days 删了 1 个旧音频", last)

    def test_voice_memos(self):
        vm = self.tmp / "Recordings"
        vm.mkdir()
        (vm / "20261210 083000-AB12CD34.m4a").write_bytes(b"new")
        (vm / "20261211 090000-11223344.m4a").write_bytes(b"new2")
        old = vm / "20250101 083000-FFEEDDCC.m4a"
        old.write_bytes(b"old")
        age(old, 400 * 86400)
        # 标题和录制时间在 CloudRecordings.db 里（时间是 2001-01-01 起的秒数）
        import sqlite3
        con = sqlite3.connect(str(vm / "CloudRecordings.db"))
        con.execute("CREATE TABLE ZCLOUDRECORDING (ZPATH TEXT, ZENCRYPTEDTITLE TEXT, ZCUSTOMLABEL TEXT, ZDATE REAL)")
        when = dt.datetime.now() - dt.timedelta(days=1)
        secs = (when.astimezone(dt.timezone.utc) - dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)).total_seconds()
        con.execute("INSERT INTO ZCLOUDRECORDING VALUES (?, ?, ?, ?)", ("20261210 083000-AB12CD34.m4a", "", "组会讨论", secs))
        con.commit()
        con.close()
        os.environ["VOICE_MEMOS_DIR"] = str(vm)
        self.addCleanup(os.environ.pop, "VOICE_MEMOS_DIR", None)
        state = {}
        msg = self.t.import_voice_memos(state)
        self.assertEqual(msg, "从语音备忘录拉了 2 段新录音")
        names = sorted(p.name for p in self.inbox.iterdir())
        self.assertIn(f"{when:%Y-%m-%d %H%M} 组会讨论.m4a", names)
        self.assertEqual(sum(n.endswith("语音备忘录.m4a") for n in names), 1)
        self.assertEqual(self.t.import_voice_memos(state), "语音备忘录里没有新录音")

    def test_lock(self):
        (self.vault / "_系统/缓存").mkdir(parents=True)
        (self.vault / "_系统/缓存/转写.lock").write_text("x", encoding="utf-8")
        self.assertEqual(self.cli("--引擎", "fake")[1], "上一轮转写还在跑，这次跳过")


class TestFileMode(Base):
    def test_file_mode_leaves_inbox_alone(self):
        src = make_wav(self.tmp / "播客 2026-11-30.wav", 3)
        out = self.tmp / "out/转写.md"
        age(make_wav(self.inbox / "别动我.wav", 2))
        code, last, outp = self.cli("--引擎", "fake", "--file", str(src), "--out", str(out))
        self.assertEqual(code, 0, outp)
        text = out.read_text(encoding="utf-8")
        self.assertIn("日期: 2026-11-30", text)
        self.assertIn("[00:05] 说话人2：好的。", text)
        self.assertTrue(src.exists() and (self.inbox / "别动我.wav").exists())
        self.assertFalse((self.vault / "_系统/录音/已转写.json").exists())

    def test_file_mode_failure_and_srt(self):
        src = make_wav(self.tmp / "a.wav", 1)
        code, last, _ = self.cli("--引擎", "fake", "--file", str(src), "--out", str(self.tmp / "o.md"), FAKE_ASR="file")
        self.assertEqual(code, 1)
        self.assertTrue(last.startswith("转写失败："))
        srt = self.tmp / "s.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
        code, _, _ = self.cli("--file", str(srt), "--out", str(self.tmp / "s.md"))
        self.assertEqual(code, 0)
        self.assertIn("[00:01] 说话人1：你好", (self.tmp / "s.md").read_text(encoding="utf-8"))

    def test_selfcheck(self):
        code, last, _ = self.cli("--自检", "--引擎", "fake")
        self.assertEqual((code, last), (0, "能用：假引擎能用"))
        code, last, _ = self.cli("--自检", "--引擎", "fake", FAKE_ASR="env")
        self.assertEqual(code, 1)
        code, last, _ = self.cli("--自检", "--引擎", "openai")
        self.assertTrue(last.startswith("不能用：不认识转写引擎"))


class TestEngines(unittest.TestCase):
    """引擎脚本里不依赖模型的部分。"""

    def test_funasr_words_to_sentences(self):
        f = load_engine("funasr")
        words = ["好", "，", "我", "们", "开", "始", "。", "你", "说", "吧", "好", "的", "老", "师", "y"]
        stamps = [[0, 100], [100, 120], [200, 300], [300, 400], [400, 500], [500, 600], [600, 620],
                  [2000, 2100], [2100, 2200], [2200, 2300], [2400, 2700], [2700, 3000], [3000, 3300], [3300, 3500], [3550, 3600]]
        text = "<|zh|><|NEUTRAL|>好，我们开始。你说吧好的老师 Y"
        turns = [[0.0, 2.3, 0], [2.35, 3.52, 1], [3.53, 3.6, 0]]  # 最后 0.05 秒的「Y」太短，并进前一段
        segs = f.segments_from_words(text, words, stamps, turns)
        self.assertEqual([(s["speaker"], s["text"]) for s in segs], [(0, "好，我们开始。"), (0, "你说吧"), (1, "好的老师 Y")])
        self.assertEqual(segs[0]["start"], 0.0)
        self.assertEqual([s["speaker"] for s in f.segments_from_words(text, words, stamps, None)], [None, None])

    def test_funasr_smooth_and_sentences(self):
        f = load_engine("funasr")
        st = [(i * 0.1, i * 0.1 + 0.1) for i in range(8)]
        self.assertEqual(f.smooth_runs([0, 0, 0, 1, 0, 0, 0, 0], st), [0] * 8)
        self.assertEqual(f.speaker_at([[0, 1, 0], [2, 3, 1]], 1.6), 1)
        segs = f.segments_from_sentences([{"start": 50, "end": 710, "spk": 1, "sentence": "大家好，"},
                                          {"start": 800, "end": 900, "spk": 0, "text": " "}])
        self.assertEqual(segs, [{"start": 0.05, "end": 0.71, "speaker": 1, "text": "大家好，"}])

    def test_dashscope(self):
        d = load_engine("dashscope")
        body = d.submit_body("oss://dir/a.m4a", "zh", True, "paraformer-v2")
        self.assertEqual(body, {"model": "paraformer-v2", "input": {"file_urls": ["oss://dir/a.m4a"]},
                                "parameters": {"diarization_enabled": True, "language_hints": ["zh", "en"]}})
        self.assertNotIn("language_hints", d.submit_body("oss://x", "auto", False)["parameters"])
        result = {"properties": {"original_duration_in_milliseconds": 9000}, "transcripts": [{"channel_id": 0, "sentences": [
            {"begin_time": 4000, "end_time": 6000, "text": "第二句", "sentence_id": 2, "speaker_id": 1},
            {"begin_time": 100, "end_time": 3820, "text": "第一句", "sentence_id": 1, "speaker_id": 0}]}]}
        self.assertEqual(d.segments_from_result(result), [{"start": 0.1, "end": 3.82, "speaker": 0, "text": "第一句"},
                                                          {"start": 4.0, "end": 6.0, "speaker": 1, "text": "第二句"}])

    def test_qwen_turns(self):
        q = load_engine("funasr-qwen")
        segs = [{"start": 0.0, "end": 2.0, "speaker": 0, "text": "大家好，"}, {"start": 2.1, "end": 4.0, "speaker": 0, "text": "开始。"},
                {"start": 4.2, "end": 6.0, "speaker": 1, "text": "好。"}, {"start": 6.5, "end": 70.0, "speaker": 1, "text": "很长"}]
        turns = q.make_turns(segs, 71.0)
        self.assertEqual([(t["speaker"], t["text"]) for t in turns], [(0, "大家好，开始。"), (1, "好。"), (1, "很长")])
        self.assertEqual(turns[0]["cut"], (0.0, 4.1))
        self.assertEqual(turns[1]["cut"], (4.1, 6.15))


if __name__ == "__main__":
    unittest.main()
