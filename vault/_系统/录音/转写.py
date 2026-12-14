# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""录音转写：把 录音收件箱/ 里的录音变成统一格式的文字稿。只用标准库（Python 3.11+），Windows、macOS、Linux 都能跑。

用法（在库根目录）：
  uv run _系统/录音/转写.py                          扫收件箱，转写新录音（每日整理会调）
  uv run _系统/录音/转写.py --file <音频或视频> --out <md>   只转一个文件到指定位置，不动收件箱和状态
  uv run _系统/录音/转写.py --安装 [引擎]             装依赖、下模型
  uv run _系统/录音/转写.py --自检                   几秒内看能不能用，打印一行结论，退出码 0 能用 / 1 不能
  加 --引擎 funasr|funasr-qwen|sensevoice|dashscope|whisper 临时换引擎；默认看 _系统/配置.toml 的 [recording] asr（auto = funasr）

做什么：
- 收件箱里的音频、视频：先转成 16kHz 单声道 wav，再交给引擎；文字稿写到 _系统/录音/文字稿/<YYYY-MM-DD HHMM 原名>.md，
  原文件挪到 _系统/录音/音频/YYYY-MM/。按 sha256 去重（状态在 _系统/录音/已转写.json）。
- 现成的文字稿（srt、vtt，文件名带「妙记」「听悟」「闪记」「转写」等的 txt、docx）：不识别，直接解析成统一格式。
- 跳过隐藏文件、iCloud 还没下载的占位文件、60 秒内还在变的文件。
- 失败的留在收件箱、记次数，连续 3 次失败挪到 _系统/录音/失败/（想重试就挪回收件箱）。
- [recording] sources 含 voice_memos（只 macOS）：先把语音备忘录里新的录音复制进收件箱。
- [recording] keep_audio_days > 0：删掉 _系统/录音/音频/ 里转写完超过这么多天的音频（文字稿不删）。

引擎是 _系统/录音/引擎/<名字>_引擎.py，各自是 uv 单文件脚本，用 `uv run --python 3.12 <脚本> <wav> <json>` 调。
它们输出 {"segments": [{"start", "end", "speaker", "text"}], ...}；退出码 10 = 这个文件有问题，11 = 环境有问题。
环境变量 ASR_RUN_DIRECT=1：不经 uv，用当前 Python 直接跑引擎（测试、调试用）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import wave
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "工具"))
from 公共 import CACHE, SYS, VAULT, config, log, now  # noqa: E402

INBOX = VAULT / "录音收件箱"
REC = SYS / "录音"
OUT_DIR = REC / "文字稿"
AUDIO_DIR = REC / "音频"
FAIL_DIR = REC / "失败"
STATE_FILE = REC / "已转写.json"
ENGINES = REC / "引擎"
ENGINE_LOG = CACHE / "转写-引擎输出.txt"
LOCK = CACHE / "转写.lock"

MEDIA = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma", ".webm", ".mp4", ".mov", ".mkv",
         ".m4v", ".3gp", ".qta", ".caf", ".aiff", ".aif"}
TEXT_HINTS = ("妙记", "听悟", "闪记", "转写", "文字稿", "transcript")
PRODUCTS = {"妙记": "飞书妙记", "听悟": "通义听悟", "闪记": "钉钉闪记", "听见": "讯飞听见"}
SETTLE_SEC = 60          # 这么多秒内改过的文件当它还在写，下一轮再说
MAX_FAIL = 3
SPK_MIN_SEC = 120        # 短于 2 分钟的不分说话人（多半是一个人口述）
LINE_MAX_SEC = 60        # 同一人连续的话合成一行，一行最多这么长
VM_FIRST_DAYS = 7        # 第一次拉语音备忘录只拉最近这么多天的
EXIT_FILE, EXIT_ENV = 10, 11
# 配置里写的名字 → 规范名；规范名 → (引擎脚本名, 额外环境变量, 来源说明)
ALIASES = {"auto": "funasr", "funasr": "funasr", "paraformer": "funasr", "sensevoice": "sensevoice",
           "funasr-qwen": "funasr-qwen", "qwen": "funasr-qwen", "两步": "funasr-qwen", "高精度": "funasr-qwen",
           "dashscope": "dashscope", "百炼": "dashscope", "bailian": "dashscope",
           "whisper": "whisper", "faster-whisper": "whisper", "mlx-whisper": "whisper"}
ENGINE_SPECS = {
    "funasr": ("funasr", {"ASR_FUNASR_MODEL": "paraformer"}, "本地转写（funasr）"),
    "sensevoice": ("funasr", {"ASR_FUNASR_MODEL": "sensevoice"}, "本地转写（funasr SenseVoice）"),
    "funasr-qwen": ("funasr-qwen", {}, "本地转写（funasr 分说话人 + Qwen3-ASR 重转文字）"),
    "dashscope": ("dashscope", {}, "云端转写（阿里云百炼 paraformer-v2）"),
    "whisper": ("whisper", {}, "本地转写（faster-whisper）"),
}
INSTALL_HINT = {
    "funasr": "要下 PyTorch、FunASR（约 300 MB）和四个模型（约 2.1 GB），一般 3–10 分钟，看网速",
    "sensevoice": "要下 PyTorch、FunASR（约 300 MB）和三个模型（约 1 GB），一般 3–8 分钟，看网速",
    "funasr-qwen": "要下 funasr 那一套（约 2.4 GB）再加 Qwen3-ASR（Mac 约 2 GB，NVIDIA 约 4.7 GB），一般 5–15 分钟",
    "dashscope": "只装几个小依赖，半分钟左右；要先设好阿里云百炼的 DASHSCOPE_API_KEY",
    "whisper": "要下 faster-whisper 和模型（large-v3-turbo 约 1.6 GB），一般 5–15 分钟，看网速",
}
VM_DIRS = [Path.home() / "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings",
           Path.home() / "Library/Application Support/com.apple.voicememos/Recordings"]


class EnvProblem(Exception):
    """环境的问题（没装好、没密钥、断网）：不算这个文件的失败次数。"""


class FileProblem(Exception):
    """这个文件本身的问题：记失败次数。"""


# ---------- 时间、名字 ----------

def hms(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def stamp(sec: float) -> str:
    """[mm:ss]，超过一小时 [hh:mm:ss]。"""
    s = int(sec)
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"[{h:02d}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


_TIME = (r"(?:(?P<ampm>上午|下午|晚上)?\s*(?P<h>\d{1,2})\s*[:：.\-_时点h]\s*(?P<m>\d{2})"
         r"(?:\s*[:：.\-_]\s*(?P<s>\d{2})|\s*分(?:\s*(?P<s2>\d{2})\s*秒)?)?|(?P<ch>\d{2})(?P<cm>\d{2})(?P<cs>\d{2})?)")
DATE_SEP_RE = re.compile(r"(?<!\d)(?P<y>20\d{2})\s*[-_./年]\s*(?P<mo>\d{1,2})\s*[-_./月]\s*(?P<d>\d{1,2})\s*日?"
                         r"(?:[\sT_,，-]*" + _TIME + r")?(?!\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(?P<y>20\d{2})(?P<mo>\d{2})(?P<d>\d{2})(?:[\sT_-]?(?P<ch>\d{2})(?P<cm>\d{2})(?P<cs>\d{2})?)?(?!\d)")


def parse_name(stem: str) -> tuple[dt.date | None, dt.time | None, str]:
    """从文件名认日期和时间，返回 (日期, 时间, 去掉日期时间后剩下的名字)。"""
    for rx in (DATE_SEP_RE, DATE_COMPACT_RE):
        for m in rx.finditer(stem):
            g = m.groupdict()
            try:
                day = dt.date(int(g["y"]), int(g["mo"]), int(g["d"]))
            except ValueError:
                continue
            t, ampm = None, g.get("ampm")
            hh, mm, ss = g.get("h") or g.get("ch"), g.get("m") or g.get("cm"), g.get("s") or g.get("s2") or g.get("cs")
            if hh is not None:
                hour = int(hh) + (12 if ampm in ("下午", "晚上") and int(hh) < 12 else 0)
                try:
                    t = dt.time(hour, int(mm), int(ss or 0))
                except ValueError:
                    t = None
            return day, t, clean_rest(stem[:m.start()] + " " + stem[m.end():])
    return None, None, clean_rest(stem)


def clean_rest(s: str) -> str:
    s = re.sub(r"[\(（\[【]\s*[\)）\]】]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_.,，、·")
    if re.fullmatch(r"[0-9A-Fa-f\-]{6,}", s):  # 语音备忘录那种随机编号
        s = ""
    return s


def safe(name: str) -> str:
    name = "".join("_" if (ord(c) < 32 or c in '<>:"/\\|?*') else c for c in name).strip(" .")
    while len(name.encode("utf-8")) > 150:
        name = name[:-1]
    return name or "录音"


def unique(folder: Path, stem: str, suffix: str) -> Path:
    p, n = folder / f"{stem}{suffix}", 2
    while p.exists():
        p = folder / f"{stem} {n}{suffix}"
        n += 1
    return p


def local(t: dt.datetime) -> dt.datetime:
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def plausible(t: dt.datetime | None) -> dt.datetime | None:
    if t and dt.datetime(2000, 1, 1) <= t <= dt.datetime.now() + dt.timedelta(days=1):
        return t
    return None


def meta_time(ffmpeg_log: str) -> dt.datetime | None:
    """从 ffmpeg 打出的元数据里找录制时间（苹果的 creationdate 带时区，最准）。"""
    found = {}
    for key, val in re.findall(r"^\s*(com\.apple\.quicktime\.creationdate|creation_time|date)\s*:\s*(\S+)", ffmpeg_log, re.M):
        found.setdefault(key, val)
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date"):
        v = found.get(key)
        if not v or not re.match(r"\d{4}-\d{2}-\d{2}T\d", v):
            continue
        v = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", v.replace("Z", "+00:00"))
        try:
            t = plausible(local(dt.datetime.fromisoformat(v)))
        except ValueError:
            continue
        if t:
            return t
    return None


def pick_time(stem: str, meta: dt.datetime | None, mtime: dt.datetime) -> tuple[dt.date, dt.time | None, str]:
    """日期时间：先认文件名，其次音频元数据，最后文件修改时间。"""
    day, t, rest = parse_name(stem)
    if day:
        if t is None:
            for c in (meta, mtime):
                if c and c.date() == day:
                    t = c.time()
                    break
        return day, t, rest
    c = meta or mtime
    return c.date(), c.time(), rest


def out_stem(day: dt.date, t: dt.time | None, rest: str) -> str:
    return safe(f"{day:%Y-%m-%d}" + (f" {t:%H%M}" if t else "") + f" {rest or '录音'}")


# ---------- 渲染 ----------

NO_SPACE_AFTER = set("。，！？；：、…」』”’）】》·,.!?;:)")


def join_text(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    if a[-1] in "。，！？；：、…」』”’）】》" or b[0] in "。，！？；：、…,.!?;:)":
        return a + b
    return a + " " + b


def render(segments: list[dict]) -> tuple[list[str], dict]:
    """统一格式：说话人按首次出现从 1 编号，同一人连续的话合成一行（一行不超过约 60 秒）。返回 (行, {原标签: 编号})。"""
    ids: dict = {}
    lines: list[dict] = []
    for s in sorted(segments, key=lambda x: (x.get("start") is None, x.get("start") or 0)):
        text = re.sub(r"\s+", " ", str(s.get("text") or "")).strip()
        if not text:
            continue
        spk = s.get("speaker")
        n = ids.setdefault(None if spk in (None, "") else str(spk), len(ids) + 1)
        start, end = s.get("start"), s.get("end")
        last = lines[-1] if lines else None
        if (last and last["n"] == n and start is not None and last["start"] is not None
                and (end if end is not None else start) - last["start"] <= LINE_MAX_SEC):
            last["text"] = join_text(last["text"], text)
            continue
        lines.append({"n": n, "start": start, "text": text})
    out = [(f"{stamp(x['start'])} " if x["start"] is not None else "") + f"说话人{x['n']}：{x['text']}" for x in lines]
    return out, ids


def write_transcript(path: Path, *, name: str, day: dt.date, duration: float | None, source: str,
                     segments: list[dict]) -> int:
    lines, ids = render(segments)
    head = ["---", f"录音: {name}", f"日期: {day:%Y-%m-%d}", f"时长: {hms(duration) if duration is not None else '未知'}",
            f"来源: {source}", f"说话人: {len(ids)}"]
    names = [k for k in ids if k and not k.lstrip("-").isdigit() and not GENERIC_SPK.match(k)]
    if names:  # 导入的文字稿里写的是人名：正文照统一格式编号，对照写在这里
        head.append("原稿说话人: " + "，".join(f"说话人{n} = {k}" for k, n in ids.items() if k))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(head + ["---"] + lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return len(lines)


# ---------- 现成文字稿 ----------

def is_text_transcript(p: Path) -> bool:
    ext = p.suffix.lower()
    return ext in {".srt", ".vtt"} or (ext in {".txt", ".docx"} and any(h in p.name.lower() for h in TEXT_HINTS))


def read_text(p: Path) -> str:
    if p.suffix.lower() == ".docx":
        return read_docx(p)
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_docx(p: Path) -> str:
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(p) as z:
            root = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise FileProblem(f"读不了 docx：{e}") from e
    paras = []
    for para in root.iter(f"{w}p"):
        buf = []
        for el in para.iter():
            if el.tag == f"{w}t":
                buf.append(el.text or "")
            elif el.tag == f"{w}tab":
                buf.append("\t")
            elif el.tag in (f"{w}br", f"{w}cr"):
                buf.append("\n")
        paras.append("".join(buf))
    return "\n".join(paras)


def to_sec(s: str) -> float:
    parts = s.replace(",", ".").split(":")
    sec = 0.0
    for x in parts:
        sec = sec * 60 + float(x)
    return sec


GENERIC_SPK = re.compile(r"(?i)^(说话人|发言人|讲话人|speaker|spk|s)\s*[_\-]?\s*\d{1,3}$")
SPK_PREFIX = re.compile(r"^\s*\[?([^\s:：\[\]（）()]{1,12}(?:\s?\d{1,3})?)\]?\s*[:：]\s*(.+)$")
TS = r"(\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)"
HEADER_RE = re.compile(r"^\s*(.{1,20}?)\s*[\(（]?" + TS + r"[\)）]?\s*$")          # 张三 00:15  /  发言人1 (00:00:15)
INLINE_TS_FIRST = re.compile(r"^\s*\[?" + TS + r"\]?\s+(.{1,20}?)\s*[:：]\s*(.+)$")  # [00:15] 说话人1：原话
INLINE_SPK_FIRST = re.compile(r"^\s*(.{1,20}?)\s*[\(（\[]?" + TS + r"[\)）\]]?\s*[:：]\s*(.+)$")  # 张三 00:15：原话


def split_speaker(text: str) -> tuple[str | None, str]:
    m = SPK_PREFIX.match(text)
    if m and (GENERIC_SPK.match(m.group(1).strip()) or re.fullmatch(r"[一-鿿]{2,4}|[A-Za-z]{2,12}", m.group(1).strip())):
        return m.group(1).strip(), m.group(2).strip()
    return None, text


def keep_real_labels(segs: list[dict]) -> list[dict]:
    """只出现一次的「XX：」多半不是说话人（比如「注意：」），还原回原话。"""
    counts: dict = {}
    for s in segs:
        if s.get("speaker"):
            counts[s["speaker"]] = counts.get(s["speaker"], 0) + 1
    for s in segs:
        spk = s.get("speaker")
        if spk and counts[spk] < 2 and not GENERIC_SPK.match(spk) and s.pop("_prefix", False):
            s["text"], s["speaker"] = f"{spk}：{s['text']}", None
        s.pop("_prefix", None)
    return segs


def parse_subtitles(text: str) -> list[dict]:
    """srt / vtt：每条字幕一段；认 <v 说话人> 和「说话人1：」这样的前缀。"""
    segs = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    arrow = re.compile(r"((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})")
    for b in blocks:
        rows = [r for r in b.split("\n") if r.strip()]
        k = next((i for i, r in enumerate(rows) if arrow.search(r)), None)
        if k is None:
            continue
        m = arrow.search(rows[k])
        body = " ".join(rows[k + 1:]).strip()
        spk = None
        v = re.match(r"<v(?:\.[^ >]*)?\s+([^>]+)>", body)
        if v:
            spk = v.group(1).strip()
        body = re.sub(r"<[^>]+>", "", body).strip()
        prefix = False
        if spk is None:
            spk, body = split_speaker(body)
            prefix = spk is not None
        if body:
            segs.append({"start": to_sec(m.group(1)), "end": to_sec(m.group(2)), "speaker": spk, "text": body, "_prefix": prefix})
    return keep_real_labels(segs)


def parse_plain(text: str) -> list[dict]:
    """txt / docx：认「张三 00:15」换行再写原话、「[00:15] 说话人1：原话」「说话人1：原话」几种；都认不出就整段算说话人1、不带时间。"""
    rows = [r.strip() for r in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    rows = [r for r in rows if r]
    if not rows:
        return []
    # 一、说话人和时间单独一行，下面是原话（飞书妙记、通义听悟、钉钉闪记的导出）
    cand = [(i, HEADER_RE.match(r).group(1).strip()) for i, r in enumerate(rows) if HEADER_RE.match(r)]
    seen = [x for _, x in cand]
    # 大多数抬头行的人名重复出现，才当成「人名 + 时间」的格式；否则只认重复出现的，免得把以时间结尾的原话当抬头
    regular = sum(1 for x in seen if seen.count(x) >= 2 or GENERIC_SPK.match(x)) * 2 > len(seen)
    heads = [i for i, x in cand if regular or seen.count(x) >= 2 or GENERIC_SPK.match(x)]
    if len(heads) >= 2:
        segs = []
        for a, b in zip(heads, heads[1:] + [len(rows)]):
            m = HEADER_RE.match(rows[a])
            body = " ".join(rows[a + 1:b]).strip()
            if body:
                segs.append({"start": to_sec(m.group(2)), "end": None, "speaker": m.group(1).strip() or None, "text": body})
        return fill_ends(segs)
    # 二、一行一句，带时间
    for rx, ti, si, xi in ((INLINE_TS_FIRST, 1, 2, 3), (INLINE_SPK_FIRST, 2, 1, 3)):
        hits = [rx.match(r) for r in rows]
        if sum(1 for h in hits if h) >= max(2, len(rows) // 2):
            segs = [{"start": to_sec(h.group(ti)), "end": None, "speaker": h.group(si).strip(), "text": h.group(xi).strip()}
                    for h in hits if h]
            return fill_ends(segs)
    # 三、「说话人：原话」，不带时间
    pairs = [split_speaker(r) for r in rows]
    labels = [s for s, _ in pairs if s]
    if len(labels) >= max(2, len(rows) // 2) and len(set(labels)) < len(labels):
        segs, cur = [], None
        for spk, body in pairs:
            if spk:
                cur = {"start": None, "end": None, "speaker": spk, "text": body}
                segs.append(cur)
            elif cur:
                cur["text"] = join_text(cur["text"], body)
        return segs
    # 四、认不出：一段一行，都算说话人1
    return [{"start": None, "end": None, "speaker": None, "text": r} for r in rows]


def fill_ends(segs: list[dict]) -> list[dict]:
    for a, b in zip(segs, segs[1:]):
        a["end"] = b["start"]
    if segs and segs[-1]["end"] is None:
        segs[-1]["end"] = segs[-1]["start"]
    return segs


def import_transcript(p: Path) -> tuple[list[dict], str, float | None]:
    """返回 (片段, 来源说明, 时长秒)。"""
    text = read_text(p)
    segs = parse_subtitles(text) if p.suffix.lower() in {".srt", ".vtt"} else parse_plain(text)
    product = next((v for k, v in PRODUCTS.items() if k in p.name), None)
    source = f"导入的文字稿（{product or p.suffix.lower().lstrip('.') + ' 文件'}）"
    times = [t for s in segs for t in (s.get("start"), s.get("end")) if t is not None]
    return segs, source, (max(times) if times else None)


# ---------- 音频 ----------

_FFMPEG: str | None = None


def find_uv() -> str | None:
    home = Path.home()
    for c in (os.environ.get("UV"), shutil.which("uv"), home / ".local/bin/uv", home / ".local/bin/uv.exe",
              home / ".cargo/bin/uv", home / ".cargo/bin/uv.exe"):
        if c and Path(c).is_file():
            return str(c)
    return None


def ffmpeg_exe(offline: bool = False) -> str:
    """用 imageio-ffmpeg 自带的 ffmpeg（不依赖系统装没装）；拿不到再找系统的。"""
    global _FFMPEG
    if _FFMPEG:
        return _FFMPEG
    exe = os.environ.get("IMAGEIO_FFMPEG_EXE")
    uv = find_uv()
    if not exe and uv:
        cmd = [uv, "run", "--no-project", "--python", "3.12", *(["--offline"] if offline else []), "--with", "imageio-ffmpeg",
               "python", "-c", "import imageio_ffmpeg as m; print(m.get_ffmpeg_exe())"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.DEVNULL, timeout=60 if offline else 900, env=child_env())
            lines = [x for x in r.stdout.splitlines() if x.strip()]
            if r.returncode == 0 and lines and Path(lines[-1].strip()).exists():
                exe = lines[-1].strip()
        except (subprocess.TimeoutExpired, OSError):
            pass
    exe = exe or shutil.which("ffmpeg")
    if not exe:
        raise EnvProblem("找不到 ffmpeg：先跑 uv run _系统/录音/转写.py --安装")
    _FFMPEG = exe
    return exe


def plain_wav(p: Path) -> bool:
    """已经是 16kHz 单声道 16 位 wav 就不用转。"""
    if p.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(p), "rb") as w:
            return w.getnchannels() == 1 and w.getframerate() == 16000 and w.getsampwidth() == 2 and w.getcomptype() == "NONE"
    except (wave.Error, EOFError, OSError):
        return False


def wav_seconds(p: Path) -> float:
    with wave.open(str(p), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def to_wav(src: Path, dst: Path) -> tuple[float, dt.datetime | None]:
    """转成 16kHz 单声道 wav，返回 (时长秒, 元数据里的录制时间)。"""
    if plain_wav(src):
        shutil.copyfile(src, dst)
        return wav_seconds(dst), None
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
           "-c:a", "pcm_s16le", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size <= 44:
        tail = [x for x in r.stderr.splitlines() if x.strip()][-1:] or ["没有输出"]
        raise FileProblem(f"转不成 wav（文件坏了或不是音频？）：{tail[0][:200]}")
    return wav_seconds(dst), meta_time(r.stderr)


def child_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "VAULT": str(VAULT)}, **extra)
    return env


def engine_name(arg: str | None) -> str:
    raw = (arg or config()["recording"].get("asr") or "auto").strip().lower()
    if raw == "none":
        return "none"
    name = ALIASES.get(raw, raw)
    if not (ENGINES / f"{spec(name)[0]}_引擎.py").exists():
        raise EnvProblem(f"不认识转写引擎「{raw}」：可选 funasr（本地，默认）、funasr-qwen（本地两步法，更准）、"
                         "sensevoice（本地，更快）、dashscope（阿里云百炼）、whisper（本地，英文为主）")
    return name


def spec(name: str) -> tuple[str, dict, str]:
    return ENGINE_SPECS.get(name, (name, {}, f"转写（{name}）"))


def hotwords() -> str:
    """[recording] hotwords（可选）：人名、术语，逗号隔开或写成列表，帮引擎认准。"""
    h = config()["recording"].get("hotwords") or []
    return "，".join(str(x).strip() for x in h if str(x).strip()) if isinstance(h, list) else str(h)


def engine_cmd(name: str, *args: str, offline: bool = False) -> list[str]:
    script = ENGINES / f"{spec(name)[0]}_引擎.py"
    if os.environ.get("ASR_RUN_DIRECT"):
        return [sys.executable, str(script), *args]
    uv = find_uv()
    if not uv:
        raise EnvProblem("找不到 uv：先照 https://docs.astral.sh/uv/ 装好 uv")
    cmd = [uv, "run", "--python", "3.12", *(["--offline"] if offline else [])]
    # Windows 上 PyPI 的 PyTorch 只有 CPU 版：有 NVIDIA 显卡时从 PyTorch 官方源拿 CUDA 版（Linux 的 PyPI 版自带 CUDA）
    if spec(name)[0] in ("funasr", "funasr-qwen") and os.name == "nt" and shutil.which("nvidia-smi"):
        cmd += ["--index", "https://download.pytorch.org/whl/cu126", "--index-strategy", "unsafe-best-match"]
    return cmd + [str(script), *args]


def run_engine(name: str, wav: Path, out: Path, duration: float, lang: str) -> dict:
    env = child_env(ASR_LANGUAGE=lang, ASR_SPK="1" if duration >= SPK_MIN_SEC else "0", ASR_HOTWORDS=hotwords(), **spec(name)[1])
    timeout = int(1800 + 3 * duration)
    logf = out.with_suffix(".log")
    try:
        with open(logf, "w", encoding="utf-8") as fh:
            r = subprocess.run(engine_cmd(name, str(wav), str(out)), stdin=subprocess.DEVNULL, stdout=fh,
                               stderr=subprocess.STDOUT, env=env, timeout=timeout, cwd=VAULT)
        code = r.returncode
    except subprocess.TimeoutExpired:
        code = -1
    except FileNotFoundError as e:
        raise EnvProblem(f"跑不了引擎：{e}") from e
    text = logf.read_text(encoding="utf-8", errors="replace") if logf.exists() else ""
    keep_log(name, wav.name, text)
    rows = [x.strip() for x in text.splitlines() if x.strip()]
    msg = next((x for x in reversed(rows) if x.startswith("错误")), rows[-1] if rows else "没有输出")[:300]
    if code == -1:
        raise FileProblem(f"超过 {timeout // 60} 分钟没转完")
    if code == EXIT_ENV or code in (1, 2):  # 1、2 多半是 uv 装依赖没成功
        raise EnvProblem(f"{name} 引擎用不了：{msg}")
    if code != 0:
        raise FileProblem(msg)
    try:
        data = json.loads(out.read_text(encoding="utf-8"))
        segs = [{"start": float(s["start"]), "end": float(s.get("end", s["start"])), "speaker": s.get("speaker"),
                 "text": str(s["text"])} for s in data["segments"]]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise FileProblem(f"引擎的输出读不懂：{e}") from e
    data["segments"] = segs
    return data


def keep_log(name: str, file: str, text: str) -> None:
    """引擎的输出留一份，出了问题好查；只留最后约 1 MB。"""
    try:
        ENGINE_LOG.parent.mkdir(parents=True, exist_ok=True)
        old = ENGINE_LOG.read_text(encoding="utf-8", errors="replace")[-1_000_000:] if ENGINE_LOG.exists() else ""
        ENGINE_LOG.write_text(old + f"\n== {now()} {name} {file}\n{text[-20000:]}", encoding="utf-8")
    except OSError:
        pass


def label(name: str, data: dict) -> str:
    return (data.get("engine") or {}).get("label") or spec(name)[2]


def transcribe(src: Path, name: str, lang: str) -> tuple[dict, float, dt.datetime | None]:
    with tempfile.TemporaryDirectory(prefix="转写-") as td:
        wav = Path(td) / "in.wav"
        duration, meta = to_wav(src, wav)
        data = run_engine(name, wav, Path(td) / "out.json", duration, lang)
    return data, duration, meta


# ---------- 收件箱 ----------

def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def rel(p: Path) -> str:
    try:
        return p.relative_to(VAULT).as_posix()
    except ValueError:
        return str(p)


def move(src: Path, folder: Path, stem: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = unique(folder, stem or src.stem, src.suffix)
    shutil.move(str(src), str(dest))
    return dest


def inbox_files() -> list[Path]:
    if not INBOX.exists():
        return []
    out = []
    for p in sorted(INBOX.rglob("*")):
        parts = p.relative_to(INBOX).parts
        if any(x.startswith(".") for x in parts[:-1]) or not p.is_file():
            continue
        out.append(p)
    return out


def icloud_placeholder(p: Path) -> str | None:
    """iCloud 没下载下来的文件是「.原名.icloud」：返回原名。"""
    if p.name.startswith(".") and p.name.endswith(".icloud"):
        return p.name[1:-len(".icloud")]
    return None


def import_voice_memos(state: dict) -> str:
    """把 Mac 语音备忘录里新的录音复制进收件箱。第一次只拉最近 7 天的。"""
    if sys.platform != "darwin" and not os.environ.get("VOICE_MEMOS_DIR"):
        return "语音备忘录只在 macOS 上能拉，跳过"
    src = Path(os.environ["VOICE_MEMOS_DIR"]) if os.environ.get("VOICE_MEMOS_DIR") else next((d for d in VM_DIRS if d.exists()), None)
    if not src:
        return "没找到语音备忘录的文件夹（这台 Mac 上没有语音备忘录的录音）"
    try:
        files = [p for p in src.iterdir() if p.suffix.lower() in (".m4a", ".qta") and not p.name.startswith(".")]
    except PermissionError:
        return ("读不到语音备忘录：要给跑这个脚本的程序开「完全磁盘访问权限」——系统设置 → 隐私与安全性 → 完全磁盘访问权限，"
                "把终端（或你的 AI 工具、定时任务用的 uv）加进去；不想开就用快捷指令把录音存进录音收件箱")
    vm = state.setdefault("_语音备忘录", {})
    since = dt.datetime.fromisoformat(vm.setdefault("起点", (dt.datetime.now() - dt.timedelta(days=VM_FIRST_DAYS)).isoformat(timespec="seconds")))
    done = set(vm.setdefault("已拉", []))
    info = voice_memo_titles(src)
    INBOX.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted(files):
        if p.name in done:
            continue
        title, when = info.get(p.name, (None, None))
        when = when or dt.datetime.fromtimestamp(p.stat().st_mtime)
        if when < since:
            continue
        stem = safe(f"{when:%Y-%m-%d %H%M} {title or '语音备忘录'}")
        dest = unique(INBOX, stem, p.suffix)
        shutil.copy2(p, dest)
        vm["已拉"].append(p.name)
        n += 1
    return f"从语音备忘录拉了 {n} 段新录音" if n else "语音备忘录里没有新录音"


def voice_memo_titles(src: Path) -> dict:
    """读 CloudRecordings.db 里的标题和录制时间；读不了就算了，文件名里也有时间。"""
    db = src / "CloudRecordings.db"
    if not db.exists():
        return {}
    out = {}
    try:
        with tempfile.TemporaryDirectory() as td:
            for suffix in ("", "-wal", "-shm"):
                if (src / f"CloudRecordings.db{suffix}").exists():
                    shutil.copy2(src / f"CloudRecordings.db{suffix}", Path(td) / f"CloudRecordings.db{suffix}")
            con = sqlite3.connect(str(Path(td) / "CloudRecordings.db"))
            cols = {r[1] for r in con.execute("PRAGMA table_info(ZCLOUDRECORDING)")}
            tcols = [c for c in ("ZENCRYPTEDTITLE", "ZCUSTOMLABEL", "ZCUSTOMLABELFORSORTING") if c in cols]  # 各版本标题放的列不同
            title = f"COALESCE({', '.join(f'NULLIF({c}, {chr(39)}{chr(39)})' for c in tcols)})" if tcols else "NULL"
            rows = con.execute(f"SELECT ZPATH, {title}, ZDATE FROM ZCLOUDRECORDING").fetchall()
            con.close()
    except (sqlite3.Error, OSError):
        return {}
    epoch = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)
    for path, title, date in rows:
        if not path:
            continue
        when = local(epoch + dt.timedelta(seconds=float(date))) if date else None
        out[Path(str(path)).name] = (str(title).strip() if title else None, when)
    return out


def clean_old_audio(days: int) -> str:
    """keep_audio_days > 0 时删掉 音频/ 里转写完超过这么多天的音频（用户自己配的）。"""
    if days <= 0 or not AUDIO_DIR.exists():
        return ""
    cutoff = time.time() - days * 86400
    n = 0
    for p in sorted(AUDIO_DIR.rglob("*")):
        if p.is_file() and p.suffix.lower() in MEDIA and p.stat().st_mtime < cutoff:
            p.unlink()
            n += 1
    for d in sorted((d for d in AUDIO_DIR.rglob("*") if d.is_dir()), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()
    if n:
        log(f"转写：按 keep_audio_days = {days} 删了 {n} 个转写完超过 {days} 天的音频（文字稿还在）")
        return f"按 keep_audio_days 删了 {n} 个旧音频"
    return ""


def process_inbox(arg_engine: str | None) -> int:
    cfg = config()["recording"]
    lang = str(cfg.get("language") or "zh")
    state = load_state()
    notes, count = [], {"ok": 0, "imported": 0, "skip": 0, "fail": 0, "empty": 0}
    if "voice_memos" in (cfg.get("sources") or []):
        msg = import_voice_memos(state)
        print(msg)
        save_state(state)
        if msg.startswith("读不到"):
            notes.append("语音备忘录没权限，见上面")
    env_error = None
    try:
        name = engine_name(arg_engine)
    except EnvProblem as e:
        name, env_error = None, str(e)
    if name == "none":
        notes.append("没开转写，音频先留在收件箱")
    for p in inbox_files():
        orig = icloud_placeholder(p)
        if orig is not None:
            if Path(orig).suffix.lower() in MEDIA or is_text_transcript(Path(orig)):
                count["skip"] += 1
                print(f"跳过 {orig}：还在 iCloud 上没下载，已请求下载，下一轮再转")
                if sys.platform == "darwin" and shutil.which("brctl"):
                    subprocess.run(["brctl", "download", str(p)], capture_output=True)
            continue
        if p.name.startswith("."):
            continue
        is_text = is_text_transcript(p)
        if not is_text and p.suffix.lower() not in MEDIA:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if time.time() - st.st_mtime < SETTLE_SEC:
            count["skip"] += 1
            print(f"跳过 {p.name}：一分钟内还在变，可能还没传完，下一轮再转")
            continue
        if not is_text and (name in (None, "none")):
            count["skip"] += 1
            continue
        try:
            h = sha256(p)
        except OSError:
            continue
        e = state.get(h) or {}
        if e.get("状态") in ("done", "empty") and (e.get("状态") == "empty" or (VAULT / e.get("文字稿", "")).is_file()):
            dest = move(p, AUDIO_DIR / "重复")
            count["skip"] += 1
            print(f"跳过 {p.name}：和已经转过的「{e.get('文件')}」一模一样，挪到了 {rel(dest)}")
            continue
        mtime = dt.datetime.fromtimestamp(st.st_mtime)
        t0 = time.time()
        try:
            if is_text:
                segs, source, duration = import_transcript(p)
                meta, engine_label = None, "导入"
            else:
                data, duration, meta = transcribe(p, name, lang)
                segs, source, engine_label = data["segments"], label(name, data), name
        except EnvProblem as ex:
            env_error = str(ex)
            count["fail"] += 1
            print(f"没转成 {p.name}：{ex}")
            name = None  # 后面的音频这一轮不再试
            continue
        except Exception as ex:  # 这个文件的问题（包括没料到的）：记次数，不影响别的文件
            count["fail"] += 1
            record_fail(state, h, p, str(ex) if isinstance(ex, FileProblem) else f"{type(ex).__name__}: {ex}")
            continue
        day, t, rest = pick_time(p.stem, meta, mtime)
        stem = out_stem(day, t, rest)
        month = AUDIO_DIR / f"{day:%Y-%m}"
        if not segs:
            dest = move(p, month, stem)
            os.utime(dest)
            state[h] = {"文件": p.name, "状态": "empty", "原件": rel(dest), "引擎": engine_label, "时间": now()}
            save_state(state)
            count["empty"] += 1
            print(f"{p.name}：没听到说话声，没写文字稿，原件挪到了 {rel(dest)}")
            continue
        md = unique(OUT_DIR, stem, ".md")
        archived_name = f"{md.stem}{p.suffix}"
        write_transcript(md, name=archived_name, day=day, duration=duration, source=source, segments=segs)
        dest = move(p, month, md.stem)
        os.utime(dest)  # 修改时间记成归档时间，keep_audio_days 按它算
        state[h] = {"文件": p.name, "状态": "done", "文字稿": rel(md), "原件": rel(dest), "引擎": engine_label, "时间": now()}
        save_state(state)
        count["imported" if is_text else "ok"] += 1
        print(f"{'导入' if is_text else '转好'} {p.name} → {rel(md)}（{hms(duration) if duration else '时长未知'}，用了 {time.time() - t0:.0f} 秒）")
    msg = clean_old_audio(int(cfg.get("keep_audio_days") or 0))
    if msg:
        notes.append(msg)
    if count["imported"]:
        notes.append(f"其中导入现成文字稿 {count['imported']} 份")
    if count["empty"]:
        notes.append(f"{count['empty']} 段没有说话声")
    if env_error:
        notes.append(f"{env_error}；先跑 uv run _系统/录音/转写.py --自检 看看")
    total = count["ok"] + count["imported"]
    tail = f"（{'；'.join(notes)}）" if notes else ""
    print(f"转写 {total} 段，跳过 {count['skip']} 段，失败 {count['fail']} 段{tail}")
    return 1 if count["fail"] or env_error else 0


def record_fail(state: dict, h: str, p: Path, msg: str) -> None:
    e = state.get(h) if (state.get(h) or {}).get("状态") == "fail" else {}
    e = dict(e or {})
    e.update({"文件": p.name, "状态": "fail", "失败": e.get("失败", 0) + 1, "错误": msg[:300], "时间": now()})
    if e["失败"] >= MAX_FAIL:
        dest = move(p, FAIL_DIR)
        e.update({"状态": "failed", "原件": rel(dest)})
        log(f"转写：{p.name} 连续 {MAX_FAIL} 次没转成（{msg[:100]}），挪到了 {rel(dest)}；想重试就挪回录音收件箱", failed=True)
        print(f"没转成 {p.name}（第 {e['失败']} 次，挪到 {rel(dest)}）：{msg}")
    else:
        print(f"没转成 {p.name}（第 {e['失败']} 次，留在收件箱下一轮再试）：{msg}")
    state[h] = e
    save_state(state)


# ---------- 单个文件、安装、自检 ----------

def process_file(src: Path, out: Path, arg_engine: str | None) -> int:
    if not src.is_file():
        print(f"转写失败：找不到 {src}")
        return 1
    try:
        if is_text_transcript(src):
            segs, source, duration = import_transcript(src)
            meta = None
        else:
            name = engine_name(arg_engine)
            if name == "none":
                print("转写失败：配置里关了转写（[recording] asr = \"none\"），可以加 --引擎 funasr 临时用")
                return 1
            data, duration, meta = transcribe(src, name, str(config()["recording"].get("language") or "zh"))
            segs, source = data["segments"], label(name, data)
    except Exception as e:
        print(f"转写失败：{e if isinstance(e, (EnvProblem, FileProblem)) else f'{type(e).__name__}: {e}'}")
        return 1
    if not segs:
        print("转写失败：没有识别出说话声")
        return 1
    day, _, _ = pick_time(src.stem, meta, dt.datetime.fromtimestamp(src.stat().st_mtime))
    n = write_transcript(out, name=src.name, day=day, duration=duration, source=source, segments=segs)
    print(f"转写好了：{out}（{hms(duration) if duration else '时长未知'}，{n} 行）")
    return 0


def install(arg: str | None) -> int:
    try:
        name = engine_name(arg)
    except EnvProblem as e:
        print(e)
        return 1
    if name == "none":
        print("配置里关了转写（[recording] asr = \"none\"），不用装；想用就改成 auto 再装")
        return 0
    print(f"开始装 {name} 引擎：{INSTALL_HINT.get(name, '')}。装的时候不用管它。", flush=True)
    print("[1/3] 准备 ffmpeg（用 imageio-ffmpeg 自带的，不用另装）……", flush=True)
    try:
        print(f"      ffmpeg：{ffmpeg_exe()}", flush=True)
        print(f"[2/3] 装 {name} 的依赖、下模型……", flush=True)
        r = subprocess.run(engine_cmd(name, "--安装"), stdin=subprocess.DEVNULL, env=child_env(**spec(name)[1]), cwd=VAULT)
    except EnvProblem as e:
        print(f"没装好：{e}")
        return 1
    if r.returncode != 0:
        print(f"没装好：{name} 引擎安装出错（上面有原因）。国内网络慢可以在 ~/.ai-second-brain/env 里加 "
              "UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple 再试")
        return 1
    print("[3/3] 自检……", flush=True)
    return selfcheck(name)


def selfcheck(arg: str | None) -> int:
    try:
        name = engine_name(arg)
        if name == "none":
            print("没开转写（[recording] asr = \"none\"）")
            return 0
        if not os.environ.get("ASR_RUN_DIRECT"):
            ffmpeg_exe(offline=True)
        r = subprocess.run(engine_cmd(name, "--自检", offline=True), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL, env=child_env(**spec(name)[1]), cwd=VAULT, timeout=120)
    except EnvProblem as e:
        print(f"不能用：{e}")
        return 1
    except subprocess.TimeoutExpired:
        print(f"不能用：{name} 引擎自检两分钟没结束")
        return 1
    rows = [x.strip() for x in (r.stdout + "\n" + r.stderr).splitlines() if x.strip()]
    if r.returncode == 0:
        print(f"能用：{rows[-1] if rows else name}")
        return 0
    why = next((x for x in reversed(rows) if x.startswith("错误")), rows[-1] if rows else "没有输出").removeprefix("错误：")
    hint = "" if "密钥" in why or "KEY" in why else "；先跑 uv run _系统/录音/转写.py --安装"
    print(f"不能用：{name}：{why[:300]}{hint}")
    return 1


def main(argv: list[str]) -> int:
    def opt(flag: str) -> str | None:
        if flag in argv:
            i = argv.index(flag)
            return argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("--") else ""
        return None

    if "-h" in argv or "--help" in argv or "--帮助" in argv:
        print(__doc__)
        return 0
    engine = opt("--引擎") or opt("--engine") or None
    if "--安装" in argv or "--install" in argv:
        return install(opt("--安装") or opt("--install") or engine)
    if "--自检" in argv or "--check" in argv:
        return selfcheck(engine)
    if opt("--file") is not None:
        src, out = opt("--file"), opt("--out")
        if not src or not out:
            print("用法：转写.py --file <音频或视频> --out <md>")
            return 2
        return process_file(Path(src).resolve(), Path(out).resolve(), engine)
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 6 * 3600:
        print("上一轮转写还在跑，这次跳过")
        return 0
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(now(), encoding="utf-8")
    try:
        return process_inbox(engine)
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
