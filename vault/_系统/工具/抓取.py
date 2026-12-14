# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx", "beautifulsoup4", "markdownify", "trafilatura", "yt-dlp", "pypdf"]
# ///
"""把一个链接（或本地文件）的原文抓进 _系统/缓存/抓取/，给 AI 写阅读摘要用。原文不进知识库。

用法：uv run _系统/工具/抓取.py <链接或本地文件路径>
输出：一行 JSON {"path", "title", "type", "url", "author", "published"}；
失败时输出 {"error", "url"}，退出码 1。

支持（type 是括号里的值）：
- 普通网页（web）：trafilatura 提正文；要登录、动态渲染的页面会报「正文太短」
- 微信公众号文章（wechat）：正文，不下图片
- B 站视频（bilibili）：简介 + 字幕；拿不到字幕就下音频转写
- YouTube（youtube）：yt-dlp 拿字幕（人工字幕优先，再自动字幕），没有就下音频转写
- 播客（podcast）：小宇宙、苹果播客的单集页，或页面里声明了 og:audio 的；找到音频直链下载转写，附节目简介
- 音频直链（audio）：.mp3 / .m4a 等，下载后转写
- PDF 链接（pdf）：pypdf 抽文字；arXiv 摘要页自动换成 PDF
- 本地文件（pdf / epub / docx / html / text）：抽文字
转写调用 `uv run _系统/录音/转写.py --file <音频> --out <md>`；转写失败就整个报 error。

可选的 cookie（放在 _系统/缓存/cookies/，没有也能用）：
- bilibili.txt：B 站登录后的 `SESSDATA=…`，或浏览器导出的 Netscape 格式 cookies.txt；有了才拿得到 AI 字幕
- youtube.txt：Netscape 格式；YouTube 要求「确认你不是机器人」时用
国内网络连不上 YouTube 等境外网站时会报清楚的错；有代理的设好 HTTPS_PROXY 再试。
装依赖慢可以设 UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from xml.etree import ElementTree as ET

sys.dont_write_bytecode = True  # 不在库里留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
from 公共 import CACHE, SYS, VAULT  # noqa: E402

OUT = CACHE / "抓取"
COOKIES = CACHE / "cookies"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".oga", ".opus", ".flac")
TRANSCRIBE_TIMEOUT = 4 * 3600


class FetchError(Exception):
    """给用户看的错误，原样放进 JSON 的 error。"""


# ---------- 小工具 ----------

def slug(s: str, n: int = 50) -> str:
    s = re.sub(r'[\\/:*?"<>|#^\[\]~\x00-\x1f]', " ", s or "")
    return re.sub(r"\s+", " ", s).strip(" .")[:n] or "untitled"


def write_cache(meta: dict, body: str) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{hashlib.md5(meta['url'].encode()).hexdigest()[:10]} {slug(meta['title'])}.md"
    head = "\n".join(f"{k}: {json.dumps(meta.get(k) or '', ensure_ascii=False)}"
                     for k in ("title", "type", "author", "url", "published"))
    path.write_text(f"---\n{head}\n---\n\n{body.strip()}\n", encoding="utf-8")
    return path


def fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


def group_segments(segs: list[tuple[float, str]], every: float = 60) -> str:
    """逐句字幕合并成约每分钟一段，带时间戳。"""
    out, buf, start = [], [], None
    for t, text in segs:
        text = (text or "").strip()
        if not text:
            continue
        if start is None:
            start = t
        buf.append(text)
        if t - start >= every:
            out.append(f"**[{fmt_ts(start)}]** " + "，".join(buf))
            buf, start = [], None
    if buf:
        out.append(f"**[{fmt_ts(start or 0)}]** " + "，".join(buf))
    return "\n\n".join(out)


def html_to_md(html: str) -> str:
    from markdownify import markdownify
    return re.sub(r"\n{3,}", "\n\n", markdownify(html or "", heading_style="ATX")).strip()


def decode_html(r) -> str:
    """响应头没写编码的（不少中文网站是 GBK），从 <meta charset> 里找。"""
    if "charset=" in r.headers.get("content-type", "").lower():
        return r.text
    m = re.search(rb"charset=[\"']?([\w-]+)", r.content[:4096], re.I)
    try:
        return r.content.decode(m.group(1).decode() if m else "utf-8", errors="replace")
    except LookupError:
        return r.content.decode("utf-8", errors="replace")


def read_cookie(name: str) -> tuple[str, Path | None]:
    """返回 (Cookie 头, Netscape 文件路径)。文件不存在返回空。"""
    f = COOKIES / name
    if not f.is_file():
        return "", None
    raw = f.read_text(encoding="utf-8", errors="replace").strip()
    if raw.startswith("# Netscape") or "\t" in raw:
        pairs = []
        for line in raw.splitlines():
            line = line.removeprefix("#HttpOnly_")
            parts = line.split("\t")
            if not line.startswith("#") and len(parts) >= 7:
                pairs.append(f"{parts[5]}={parts[6]}")
        return "; ".join(pairs), f
    return (raw if "=" in raw else f"SESSDATA={raw}"), None


def client():
    import httpx
    return httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True)


def get(c, url: str, **kw):
    r = c.get(url, **kw)
    if r.status_code >= 400:
        raise FetchError(f"打开 {url} 失败：HTTP {r.status_code}" + ("（可能要登录或被网站拦了）" if r.status_code in (401, 403) else ""))
    return r


# ---------- 转写（交给 _系统/录音/转写.py） ----------

def transcriber() -> tuple[str, Path]:
    """转写要用的 uv 和脚本；缺了就在下载音频之前报错。"""
    script = SYS / "录音" / "转写.py"
    if not script.exists():
        raise FetchError("没有字幕，要转写音频，但转写脚本 _系统/录音/转写.py 不存在")
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise FetchError("没有字幕，要转写音频，但找不到 uv 命令")
    return uv, script


def transcribe(audio: Path, work: Path) -> str:
    uv, script = transcriber()
    out = work / "转写.md"
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["VAULT"] = str(VAULT)
    try:
        p = subprocess.run([uv, "run", str(script), "--file", str(audio), "--out", str(out)], cwd=VAULT, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=TRANSCRIBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise FetchError(f"转写超过 {TRANSCRIBE_TIMEOUT // 3600} 小时没完成")
    text = out.read_text(encoding="utf-8", errors="replace").strip() if out.exists() else ""
    if p.returncode != 0 or not text:
        tail = ((p.stderr or "") + (p.stdout or "")).strip().splitlines()[-1:] or ["没有输出"]
        raise FetchError(f"转写失败（退出码 {p.returncode}）：{tail[0][:300]}")
    return re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()


def download(c, url: str, work: Path, name: str = "audio") -> Path:
    transcriber()
    ext = Path(urlparse(url).path).suffix.lower()
    path = work / (name + (ext if ext in AUDIO_EXT else ".mp3"))
    with c.stream("GET", url) as r:
        if r.status_code >= 400:
            raise FetchError(f"下载音频失败：HTTP {r.status_code}")
        with open(path, "wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                f.write(chunk)
    return path


# ---------- yt-dlp（B 站、YouTube） ----------

class _Silent:
    """yt-dlp 的报错由我们写进 JSON，不再打到屏幕上。"""
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def ydl_opts(cookie_header: str = "", cookie_file: Path | None = None, **more) -> dict:
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 20, "logger": _Silent(), **more}
    if cookie_file:
        opts["cookiefile"] = str(cookie_file)
    elif cookie_header:
        opts["http_headers"] = {"Cookie": cookie_header}
    return opts


def ydl_audio(url: str, work: Path, **cookie) -> Path:
    import yt_dlp
    transcriber()
    opts = ydl_opts(**cookie, format="bestaudio/best", outtmpl=str(work / "audio.%(ext)s"))
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([url])
    got = [p for p in work.glob("audio.*") if not p.name.endswith(".part")]
    if not got:
        raise FetchError("音频没下载下来")
    return got[0]


def ydl_error(e: Exception, url: str) -> FetchError:
    if isinstance(e, FetchError):
        return e
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
    host = urlparse(url).netloc
    if re.search(r"timed out|Unable to download|Connection|getaddrinfo|Network is unreachable|reset by peer", msg, re.I):
        return FetchError(f"连不上 {host}（国内网络访问境外网站通常要代理，设好 HTTPS_PROXY 再试）：{msg[:200]}")
    if re.search(r"rate-limited|HTTP Error 429", msg, re.I):
        return FetchError(f"{host} 暂时限流了，过一小时再试；常用的话把浏览器导出的 cookies.txt 放进 _系统/缓存/cookies/")
    if re.search(r"Sign in|not a bot|confirm you", msg, re.I):
        return FetchError(f"{host} 要求登录或人机验证：把浏览器导出的 cookies.txt 放进 _系统/缓存/cookies/ 再试（{msg[:150]}）")
    return FetchError(f"yt-dlp 出错：{msg[:300]}")


# ---------- 公众号 ----------

def fetch_wechat(url: str, c) -> tuple[dict, str]:
    from bs4 import BeautifulSoup
    html = decode_html(get(c, url))
    if "js_content" not in html:
        if "环境异常" in html or "验证" in html:
            raise FetchError("微信返回了验证页（环境异常），过一会儿再试或手动打开")
        if "已被发布者删除" in html or "违规" in html:
            raise FetchError("这篇公众号文章已被删除或屏蔽")
    soup = BeautifulSoup(html, "html.parser")

    def js_var(name):
        m = re.search(rf'var {name}\s*=\s*(?:htmlDecode\()?"([^"]*)"', html)
        return m.group(1) if m else ""

    og = soup.find("meta", property="og:title")
    title = (og.get("content") if og else "") or js_var("msg_title") or "公众号文章"
    name_tag = soup.select_one("#js_name")
    author = js_var("nickname") or (name_tag.get_text(strip=True) if name_tag else "")
    ct = js_var("ct")
    published = dt.date.fromtimestamp(int(ct)).isoformat() if ct.isdigit() else ""
    content = soup.select_one("#js_content")
    if content is None:
        raise FetchError("没找到正文（文章可能已删除或要验证）")
    for img in content.find_all("img"):
        img.decompose()
    return {"title": title, "author": author, "published": published, "type": "wechat"}, html_to_md(str(content))


# ---------- B 站 ----------

def fetch_bili(url: str, c, work: Path) -> tuple[dict, str]:
    if "b23.tv" in url:
        url = str(get(c, url).url)
    m = re.search(r"(BV[0-9A-Za-z]{10})", url)
    av = re.search(r"/av(\d+)", url)
    if not (m or av):
        raise FetchError(f"认不出 BV 号：{url}")
    params = {"bvid": m.group(1)} if m else {"aid": av.group(1)}
    page = int((parse_qs(urlparse(url).query).get("p") or ["1"])[0])
    cookie_header, cookie_file = read_cookie("bilibili.txt")
    headers = {"Referer": "https://www.bilibili.com", **({"Cookie": cookie_header} if cookie_header else {})}
    view = get(c, "https://api.bilibili.com/x/web-interface/view", params=params, headers=headers).json()
    if view.get("code") != 0:
        raise FetchError(f"B 站接口报错：{view.get('message')}")
    d = view["data"]
    bvid = d.get("bvid") or params.get("bvid")
    pages = d.get("pages") or [{"cid": d["cid"]}]
    cid = pages[min(page, len(pages)) - 1]["cid"]
    canon = f"https://www.bilibili.com/video/{bvid}" + (f"?p={page}" if page > 1 else "")

    segs, how = [], ""
    try:
        p = get(c, "https://api.bilibili.com/x/player/v2", params={"bvid": bvid, "cid": cid}, headers=headers).json()
        subs = ((p.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
        subs.sort(key=lambda s: (not s.get("lan", "").startswith(("zh", "ai-zh")), s.get("lan", "").startswith("ai")))
        if subs:
            su = subs[0]["subtitle_url"]
            su = "https:" + su if su.startswith("//") else su
            segs = [(x["from"], x["content"]) for x in get(c, su).json().get("body", [])]
            how = f"B 站字幕（{subs[0].get('lan_doc', '')}）"
    except (FetchError, ValueError, KeyError):
        segs = []
    if segs:
        text = group_segments(segs)
    else:
        try:
            audio = ydl_audio(canon, work, cookie_header=cookie_header, cookie_file=cookie_file)
        except Exception as e:
            raise ydl_error(e, canon)
        text = transcribe(audio, work)
        how = "语音转写（没有字幕" + ("" if cookie_header else "；放 _系统/缓存/cookies/bilibili.txt 可以拿 AI 字幕") + "，可能有错别字）"
    meta = {"title": d["title"], "author": d["owner"]["name"], "type": "bilibili", "url": canon,
            "published": dt.date.fromtimestamp(d["pubdate"]).isoformat() if d.get("pubdate") else ""}
    stat = d.get("stat", {})
    info = (f"- UP 主：{d['owner']['name']}\n- 时长：{fmt_ts(d.get('duration', 0))}\n"
            f"- 播放 {stat.get('view', '?')} · 点赞 {stat.get('like', '?')} · 收藏 {stat.get('favorite', '?')}\n"
            f"- 文字来源：{how}\n\n### 简介\n\n{(d.get('desc') or '').strip()}\n\n### 字幕\n\n")
    return meta, info + text


# ---------- YouTube ----------

SUB_LANGS = ("zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK", "en", "en-US", "en-GB")


def pick_sub(info: dict) -> tuple[str, dict] | None:
    """人工字幕优先；自动字幕先挑原语言（-orig），再按中文、英文。"""
    for pool, prefer_orig in ((info.get("subtitles") or {}, False), (info.get("automatic_captions") or {}, True)):
        keys = [k for k in pool if k != "live_chat"]
        order = ([k for k in keys if k.endswith("-orig")] if prefer_orig else []) + [k for k in SUB_LANGS if k in pool]
        if not prefer_orig:
            order += keys
        for lang in order:
            fmts = {f.get("ext"): f for f in pool.get(lang) or [] if f.get("url")}
            for ext in ("json3", "vtt", "srt"):  # srt 和 vtt 一样解析
                if ext in fmts:
                    return lang, fmts[ext]
    return None


def parse_json3(data: dict) -> list[tuple[float, str]]:
    segs = []
    for ev in data.get("events") or []:
        text = "".join(s.get("utf8", "") for s in ev.get("segs") or []).replace("\n", " ").strip()
        if text:
            segs.append((ev.get("tStartMs", 0) / 1000, text))
    return segs


def parse_vtt(text: str) -> list[tuple[float, str]]:
    segs, last = [], ""
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        m = re.search(r"(\d+):(\d{2}):(\d{2})[.,](\d+)\s*-->|(\d{2}):(\d{2})[.,](\d+)\s*-->", block)
        if not m:
            continue
        t = (int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])) if m[1] else (int(m[5]) * 60 + int(m[6]))
        lines = [re.sub(r"<[^>]+>", "", x).strip() for x in block.split("\n") if "-->" not in x and x.strip()]
        lines = [x for x in lines if x and not x.isdigit()]
        for x in lines:  # 自动字幕会滚动重复上一行
            if x != last:
                segs.append((float(t), x))
                last = x
    return segs


def fetch_youtube(url: str, c, work: Path) -> tuple[dict, str]:
    import yt_dlp
    _, cookie_file = read_cookie("youtube.txt")
    try:
        with yt_dlp.YoutubeDL(ydl_opts(cookie_file=cookie_file, skip_download=True)) as y:
            info = y.extract_info(url, download=False)
    except Exception as e:
        raise ydl_error(e, url)
    picked, segs, how = pick_sub(info), [], ""
    if picked:
        lang, fmt = picked
        try:
            r = get(c, fmt["url"])
            segs = parse_json3(r.json()) if fmt.get("ext") == "json3" else parse_vtt(r.text)
            how = f"YouTube 字幕（{lang}）"
        except (FetchError, ValueError):
            segs = []
    if segs:
        text = group_segments(segs)
    else:
        try:
            audio = ydl_audio(info.get("webpage_url") or url, work, cookie_file=cookie_file)
        except Exception as e:
            raise ydl_error(e, url)
        text = transcribe(audio, work)
        how = "语音转写（没有字幕，可能有错别字）"
    up = info.get("upload_date") or ""
    meta = {"title": info.get("title") or url, "author": info.get("channel") or info.get("uploader") or "",
            "published": f"{up[:4]}-{up[4:6]}-{up[6:8]}" if len(up) == 8 else "", "type": "youtube",
            "url": info.get("webpage_url") or url}
    head = (f"- 频道：{meta['author']}\n- 时长：{fmt_ts(info.get('duration') or 0)}\n"
            f"- 播放 {info.get('view_count', '?')} · 点赞 {info.get('like_count', '?')}\n- 文字来源：{how}\n\n"
            f"### 简介\n\n{(info.get('description') or '').strip()}\n\n### 字幕\n\n")
    return meta, head + text


# ---------- 播客 ----------

def find_audio(html: str, base: str) -> str:
    """页面里的音频直链：og:audio、<audio>/<source>、正文里的 .mp3/.m4a 链接。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    for prop in ("og:audio", "og:audio:url", "og:audio:secure_url", "twitter:player:stream"):
        tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if tag and tag.get("content"):
            return urljoin(base, tag["content"])
    for tag in soup.find_all(["audio", "source"]):
        if tag.get("src"):
            return urljoin(base, tag["src"])
    m = re.search(r"https?://[^\s\"'<>]+?\.(?:mp3|m4a|aac|ogg|opus|wav)(?:\?[^\s\"'<>]*)?", html.replace("\\/", "/"))
    return m.group(0) if m else ""


def podcast_body(c, work: Path, audio: str, show: str, notes: str) -> str:
    text = transcribe(download(c, audio, work), work)
    return (f"- 节目：{show}\n- 音频：{audio}\n- 文字来源：语音转写（可能有错别字）\n\n"
            f"### 简介\n\n{notes.strip()}\n\n### 转写\n\n{text}")


def walk_json(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from walk_json(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk_json(v)


def fetch_xiaoyuzhou(url: str, c, work: Path) -> tuple[dict, str]:
    from bs4 import BeautifulSoup
    html = decode_html(get(c, url))
    soup = BeautifulSoup(html, "html.parser")
    ep = {}
    data = soup.find("script", id="__NEXT_DATA__")
    if data and data.string:
        try:
            ep = next((o for o in walk_json(json.loads(data.string)) if isinstance(o.get("enclosure"), dict)), {})
        except ValueError:
            ep = {}
    audio = (ep.get("enclosure") or {}).get("url") or find_audio(html, url)
    if not audio:
        raise FetchError("小宇宙页面里没找到音频地址（页面可能改版了）")
    og = soup.find("meta", property="og:title")
    title = ep.get("title") or (og.get("content") if og else "") or "小宇宙单集"
    pod = ep.get("podcast") or {}
    show = pod.get("title") or ""
    notes = html_to_md(ep.get("shownotes") or "") or ep.get("description") or ""
    meta = {"title": title, "author": pod.get("author") or show, "type": "podcast",
            "published": str(ep.get("pubDate") or "")[:10]}
    return meta, podcast_body(c, work, audio, show, notes)


def fetch_apple(url: str, c, work: Path) -> tuple[dict, str]:
    pid = re.search(r"/id(\d+)", url)
    tid = (parse_qs(urlparse(url).query).get("i") or [""])[0]
    if not pid:
        raise FetchError("认不出苹果播客的节目编号（链接里应有 /id数字）")
    ep, feed = {}, ""
    try:
        res = get(c, "https://itunes.apple.com/lookup",
                  params={"id": pid.group(1), "entity": "podcastEpisode", "limit": 300}).json().get("results") or []
        feed = next((r.get("feedUrl") for r in res if r.get("feedUrl")), "")
        ep = next((r for r in res if tid and str(r.get("trackId")) == tid), {})
    except (FetchError, ValueError):
        pass
    if not ep:  # 太老的单集 lookup 里没有：按页面标题去 RSS 里找
        if not tid:
            raise FetchError("这是节目页不是单集页：请给某一集的链接（带 ?i=）")
        html = decode_html(get(c, url))
        audio = find_audio(html, url)
        og = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        title = (og.group(1) if og else "").strip()
        if not audio and feed and title:
            rss = get(c, feed).text
            for item in re.findall(r"<item>.*?</item>", rss, re.S):
                if title[:20] in item:
                    m = re.search(r'<enclosure[^>]+url="([^"]+)"', item)
                    audio = m.group(1) if m else ""
                    break
        if not audio:
            raise FetchError("苹果播客页面里没找到这一集的音频地址")
        ep = {"trackName": title, "episodeUrl": audio}
    meta = {"title": ep.get("trackName") or "苹果播客单集", "author": ep.get("collectionName") or ep.get("artistName") or "",
            "type": "podcast", "published": (ep.get("releaseDate") or "")[:10]}
    return meta, podcast_body(c, work, ep["episodeUrl"], meta["author"], ep.get("description") or "")


def fetch_audio_url(url: str, c, work: Path) -> tuple[dict, str]:
    name = unquote(Path(urlparse(url).path).stem) or "音频"
    text = transcribe(download(c, url, work), work)
    return {"title": name, "author": "", "published": "", "type": "audio"}, f"- 文字来源：语音转写（可能有错别字）\n\n{text}"


# ---------- PDF / EPUB / DOCX ----------

def pdf_text(data: bytes) -> tuple[dict, str]:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as e:
        raise FetchError(f"PDF 打不开：{e}")
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            raise FetchError("PDF 加了密码，打不开")
    pages = []
    for i, page in enumerate(reader.pages, 1):
        try:
            t = (page.extract_text() or "").strip()
        except Exception:
            t = ""
        if t:
            pages.append(f"<!-- 第 {i} 页 -->\n{t}")
    body = "\n\n".join(pages)
    if len(re.sub(r"\s", "", body)) < 50:
        raise FetchError("PDF 里抽不出文字（可能是扫描件，要先 OCR）")
    info = reader.metadata or {}
    meta = {"title": (getattr(info, "title", None) or "").strip(), "author": (getattr(info, "author", None) or "").strip(),
            "published": ""}
    created = info.get("/CreationDate") if hasattr(info, "get") else None
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})", str(created or ""))
    if m:
        meta["published"] = f"{m[1]}-{m[2]}-{m[3]}"
    return meta, f"- 共 {len(reader.pages)} 页\n\n{body}"


def fetch_pdf_url(url: str, c) -> tuple[dict, str]:
    r = get(c, url)
    meta, body = pdf_text(r.content)
    meta["title"] = meta["title"] or unquote(Path(urlparse(url).path).stem) or url
    return {**meta, "type": "pdf"}, body


def fetch_arxiv(url: str, c) -> tuple[dict, str]:
    aid = re.search(r"arxiv\.org/(?:abs|pdf|html)/([^\s?#]+?)(?:\.pdf)?(?:[?#]|$)", url).group(1)
    meta, body = fetch_pdf_url(f"https://arxiv.org/pdf/{aid}", c)
    try:  # 标题、作者从 arXiv 接口拿，PDF 里常常没有
        atom = get(c, "https://export.arxiv.org/api/query", params={"id_list": aid}).text
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entry = ET.fromstring(atom).find("a:entry", ns)
        if entry is not None:
            meta["title"] = re.sub(r"\s+", " ", entry.findtext("a:title", "", ns)).strip() or meta["title"]
            meta["author"] = "、".join(a.findtext("a:name", "", ns) for a in entry.findall("a:author", ns)) or meta["author"]
            meta["published"] = entry.findtext("a:published", "", ns)[:10] or meta["published"]
    except Exception:
        pass
    return {**meta, "url": f"https://arxiv.org/abs/{aid}"}, body


def epub_text(path: Path) -> tuple[dict, str]:
    from bs4 import BeautifulSoup
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise FetchError("EPUB 文件坏了（不是有效的 zip）")
    with z:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(e.get("full-path") for e in container.iter() if e.tag.endswith("rootfile"))
        opf = ET.fromstring(z.read(opf_path))
        base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""

        def dc(name):
            return next(((e.text or "").strip() for e in opf.iter() if e.tag.endswith("}" + name)), "")

        manifest = {e.get("id"): e.get("href") for e in opf.iter() if e.tag.endswith("}item")}
        spine = [e.get("idref") for e in opf.iter() if e.tag.endswith("}itemref")]
        chapters = []
        for idref in spine:
            href = manifest.get(idref)
            if not href:
                continue
            try:
                raw = z.read(base + unquote(href.split("#")[0]))
            except KeyError:
                continue
            soup = BeautifulSoup(raw, "html.parser")
            md = html_to_md(str(soup.body or soup))
            if md:
                chapters.append(md)
    if not chapters:
        raise FetchError("EPUB 里没有抽出文字")
    return {"title": dc("title") or path.stem, "author": dc("creator"), "published": dc("date")[:10]}, "\n\n".join(chapters)


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(path: Path) -> tuple[dict, str]:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise FetchError("DOCX 文件坏了（不是有效的 zip）")
    with z:
        doc = ET.fromstring(z.read("word/document.xml"))
        core = ET.fromstring(z.read("docProps/core.xml")) if "docProps/core.xml" in z.namelist() else None

    def para(p) -> str:
        out = []
        for e in p.iter():
            if e.tag == W + "t":
                out.append(e.text or "")
            elif e.tag == W + "tab":
                out.append("\t")
            elif e.tag in (W + "br", W + "cr"):
                out.append("\n")
        text = "".join(out).strip()
        style = p.find(f"{W}pPr/{W}pStyle")
        val = (style.get(W + "val") if style is not None else "") or ""
        m = re.search(r"(?:heading|标题)\s*(\d)", val, re.I) or re.fullmatch(r"(\d)", val)
        if text and val.lower() == "title":
            return "# " + text
        if text and m:
            return "#" * min(int(m.group(1)) + 1, 6) + " " + text
        return text

    lines = []
    body = doc.find(W + "body")
    for el in (body if body is not None else []):
        if el.tag == W + "p":
            lines.append(para(el))
        elif el.tag == W + "tbl":
            for row in el.iter(W + "tr"):
                cells = [" ".join(para(p) for p in tc.iter(W + "p")).strip() for tc in row.iter(W + "tc")]
                lines.append("| " + " | ".join(cells) + " |")
    text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(x for x in lines if x)).strip()
    if not text:
        raise FetchError("DOCX 里没有抽出文字")
    meta = {"title": path.stem, "author": "", "published": ""}
    if core is not None:
        for e in core:
            tag = e.tag.rsplit("}", 1)[-1]
            if tag == "title" and (e.text or "").strip():
                meta["title"] = e.text.strip()
            elif tag == "creator":
                meta["author"] = (e.text or "").strip()
            elif tag == "created":
                meta["published"] = (e.text or "")[:10]
    return meta, text


def fetch_local(path: Path) -> tuple[dict, str]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        meta, body = pdf_text(path.read_bytes())
        meta["title"] = meta["title"] or path.stem
        return {**meta, "type": "pdf"}, body
    if ext == ".epub":
        meta, body = epub_text(path)
        return {**meta, "type": "epub"}, body
    if ext == ".docx":
        meta, body = docx_text(path)
        return {**meta, "type": "docx"}, body
    if ext in (".html", ".htm"):
        import trafilatura
        html = path.read_text(encoding="utf-8", errors="replace")
        body = trafilatura.extract(html, output_format="markdown", include_links=True) or html_to_md(html)
        md = trafilatura.extract_metadata(html)
        return {"title": (md.title if md else "") or path.stem, "author": (md.author if md else "") or "",
                "published": (md.date if md else "") or "", "type": "html"}, body
    if ext in (".txt", ".md", ".markdown"):
        return {"title": path.stem, "author": "", "published": "", "type": "text"}, path.read_text(encoding="utf-8", errors="replace")
    if ext == ".doc":
        raise FetchError("老式 .doc 读不了：用 Word 或 WPS 另存为 .docx 再试")
    raise FetchError(f"不认识的本地文件类型：{ext or '没有扩展名'}（支持 PDF、EPUB、DOCX、HTML、TXT）")


# ---------- 普通网页 ----------

def fetch_web(url: str, c, work: Path) -> tuple[dict, str]:
    import trafilatura
    r = get(c, url)
    ctype = r.headers.get("content-type", "").lower()
    final = str(r.url)
    if "application/pdf" in ctype or r.content[:5] == b"%PDF-":
        meta, body = pdf_text(r.content)
        meta["title"] = meta["title"] or unquote(Path(urlparse(final).path).stem) or url
        return {**meta, "type": "pdf"}, body
    if ctype.startswith("audio/"):
        return fetch_audio_url(final, c, work)
    html = decode_html(r)
    md = trafilatura.extract_metadata(html, default_url=final)
    if re.search(r'<meta[^>]+property=["\']og:audio', html, re.I):  # 页面声明了自己的主音频：当播客
        audio = find_audio(html, final)
        if audio:
            title = (md.title if md else "") or url
            body = trafilatura.extract(html, output_format="markdown", url=final) or ""
            meta = {"title": title, "author": (md.author or md.sitename) if md else "",
                    "published": (md.date if md else "") or "", "type": "podcast"}
            return meta, podcast_body(c, work, audio, (md.sitename if md else "") or "", body)
    body = trafilatura.extract(html, output_format="markdown", include_links=True, url=final, favor_recall=True) or ""
    if len(body) < 200:
        raise FetchError("正文提取失败或太短（可能要登录、是动态渲染的页面，如知乎、即刻、小红书）")
    return {"title": (md.title if md else "") or url, "author": ((md.author or md.sitename) if md else "") or "",
            "published": (md.date if md else "") or "", "type": "web"}, body


# ---------- 入口 ----------

def local_path(arg: str) -> Path | None:
    if arg.startswith("file://"):
        return Path(unquote(urlparse(arg).path.lstrip("/") if os.name == "nt" else urlparse(arg).path))
    if re.match(r"^[a-zA-Z][\w+.-]*://", arg):
        return None
    p = Path(arg).expanduser()
    return p if p.exists() else None


def fetch(arg: str, work: Path) -> dict:
    path = local_path(arg)
    if path is not None:
        if not path.is_file():
            raise FetchError(f"不是文件：{path}")
        meta, body = fetch_local(path)
        meta["url"] = str(path.resolve())
    else:
        url = arg if re.match(r"^https?://", arg) else "https://" + arg
        host = urlparse(url).netloc.lower()
        upath = urlparse(url).path.lower()
        with client() as c:
            if "mp.weixin.qq.com" in host:
                meta, body = fetch_wechat(url, c)
            elif host.endswith(("bilibili.com", "b23.tv")):
                meta, body = fetch_bili(url, c, work)
            elif host.endswith(("youtube.com", "youtu.be")):
                meta, body = fetch_youtube(url, c, work)
            elif host.endswith("xiaoyuzhoufm.com"):
                meta, body = fetch_xiaoyuzhou(url, c, work)
            elif host == "podcasts.apple.com":
                meta, body = fetch_apple(url, c, work)
            elif host.endswith("arxiv.org") and re.search(r"/(abs|pdf|html)/", upath):
                meta, body = fetch_arxiv(url, c)
            elif upath.endswith(".pdf"):
                meta, body = fetch_pdf_url(url, c)
            elif upath.endswith(AUDIO_EXT):
                meta, body = fetch_audio_url(url, c, work)
            else:
                meta, body = fetch_web(url, c, work)
        meta.setdefault("url", url)
    path = write_cache(meta, body)
    return {"path": str(path), "title": meta.get("title") or "", "type": meta.get("type") or "",
            "url": meta["url"], "author": meta.get("author") or "", "published": str(meta.get("published") or "")}


def friendly(e: Exception, arg: str) -> str:
    if isinstance(e, FetchError):
        return str(e)
    name = type(e).__name__
    host = urlparse(arg if "://" in arg else "https://" + arg).netloc
    if name in ("ConnectError", "ConnectTimeout", "ReadTimeout", "TimeoutException", "PoolTimeout", "ProxyError"):
        return f"连不上 {host}（{name}；国内网络访问境外网站通常要代理，设好 HTTPS_PROXY 再试）"
    if name in ("RemoteProtocolError", "ReadError"):
        return f"{host} 中途断开了连接（{name}），过一会儿再试"
    return f"{name}: {e}"


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    arg = sys.argv[1].strip()
    try:
        with tempfile.TemporaryDirectory() as td:
            result = fetch(arg, Path(td))
        print(json.dumps(result, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"error": friendly(e, arg), "url": arg}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
