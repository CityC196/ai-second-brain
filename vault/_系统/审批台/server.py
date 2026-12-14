#!/usr/bin/env python3
"""审批台本地服务：给审批台页面存取数据、收手机上传的文件。只用 Python 3.10+ 标准库。

用法（在库的根目录运行）：
  python3 _系统/审批台/server.py            只在这台电脑上打开
  python3 _系统/审批台/server.py --lan      同一个 Wi-Fi 下手机也能打开，要带令牌
  python3 _系统/审批台/server.py --open     顺便打开浏览器
  python3 _系统/审批台/server.py --port 8766

库根目录：环境变量 VAULT，没有就用本文件往上两级。
配置：_系统/配置.toml 里的 [dashboard] port / lan / assistant_name，[schedule] daily。
数据：_系统/数据/<集合>/<文档编号>.json，一个文档一个文件；编号里除字母、数字、_、- 以外的字符写成 %XX。

接口：
  GET    /api/<集合>            全部文档 {"docs": [{"id", "data"}]}，带 ETag
  GET    /api/<集合>/<编号>     一个文档
  PUT    /api/<集合>/<编号>     整份写
  PATCH  /api/<集合>/<编号>     合并字段，没有就新建
  DELETE /api/<集合>/<编号>
  GET    /api/config            {"assistant_name", "daily_time"}
  POST   /api/upload            请求体就是文件，文件名放在 X-File-Name 头（URL 编码）或 ?name=
  POST   /api/note              {"text": "..."}，存成库根下「YYYY-MM-DD HHMM 随手记.md」
页面：/ 审批台，/upload 上传页。
"""
import argparse
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
import re
import secrets
import socket
import sys
import threading
import unicodedata
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
MAX_UPLOAD = 2 * 1024 ** 3          # 单个文件上限 2GB
MAX_JSON = 32 * 1024 ** 2           # 一次写入的 JSON 上限
CHUNK = 1024 * 1024
RECENT_KEEP = 100                   # 上传记录只留最近这么多条
SAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
COLLECTION = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
COOKIE = "sb_token"
DEFAULTS = {"port": 8765, "lan": False, "assistant_name": "AI", "daily_time": "00:30"}
AUDIO = {"mp3", "m4a", "wav", "aac", "flac", "ogg", "oga", "opus", "wma", "amr", "aif", "aiff", "caf", "weba"}
VIDEO = {"mp4", "mov", "m4v", "avi", "mkv", "webm", "wmv", "flv", "3gp", "mpeg", "mpg", "ts", "mts"}
INBOX = "录音收件箱"
STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/upload": ("upload.html", "text/html"), "/upload.html": ("upload.html", "text/html"),
          "/shim.js": ("shim.js", "text/javascript")}
_lock = threading.Lock()


class BadRequest(Exception):
    pass


# ---------- 库和配置 ----------

def vault_root():
    return Path(os.environ.get("VAULT") or HERE.parents[1]).expanduser().resolve()


def data_dir(root):
    return Path(root) / "_系统" / "数据"


def _mini_toml(text):
    """Python 3.10 没有 tomllib 时用：只认 [节]、键 = "字符串" / 数字 / true / false。"""
    out = {}
    cur = out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[\s*([A-Za-z0-9_.-]+)\s*\]", line)
        if m:
            cur = out
            for part in m.group(1).split("."):
                cur = cur.setdefault(part, {})
            continue
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*(.+)$', line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        q = re.match(r'^"((?:[^"\\]|\\.)*)"|^\'([^\']*)\'', val)
        if q:
            cur[key] = q.group(2) if q.group(1) is None else q.group(1).replace('\\"', '"').replace("\\\\", "\\")
            continue
        val = val.split("#", 1)[0].strip()
        if val in ("true", "false"):
            cur[key] = val == "true"
        elif re.fullmatch(r"[+-]?\d+", val):
            cur[key] = int(val)
    return out


def read_config(root):
    cfg = dict(DEFAULTS)
    try:
        text = (Path(root) / "_系统" / "配置.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return cfg
    try:
        import tomllib
        data = tomllib.loads(text)
    except ImportError:
        data = _mini_toml(text)
    except Exception:
        return cfg
    dash, sch = data.get("dashboard"), data.get("schedule")
    if isinstance(dash, dict):
        port = dash.get("port")
        if isinstance(port, int) and not isinstance(port, bool) and 0 <= port <= 65535:
            cfg["port"] = port
        if isinstance(dash.get("lan"), bool):
            cfg["lan"] = dash["lan"]
        name = dash.get("assistant_name")
        if isinstance(name, str) and name.strip() and len(name.strip()) <= 32:
            cfg["assistant_name"] = name.strip()
    if isinstance(sch, dict):
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(sch.get("daily", "")))
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            cfg["daily_time"] = f"{int(m.group(1)):02d}:{m.group(2)}"
    return cfg


def load_token(root):
    """局域网令牌：第一次用时随机生成，存在 _系统/数据/.token。"""
    path = data_dir(root) / ".token"
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 16:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(18)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    return tok


# ---------- 文档存取（导出脚本和 决定.py 用同一套存法） ----------

def encode_id(doc_id):
    return "".join(c if c in SAFE else "".join("%%%02X" % b for b in c.encode("utf-8")) for c in doc_id)


def decode_id(stem):
    return unquote(stem, errors="strict")


def doc_path(root, col, doc_id):
    if not isinstance(col, str) or not COLLECTION.match(col):
        raise BadRequest("集合名只能用字母、数字、_、-")
    if not isinstance(doc_id, str) or not doc_id or doc_id in (".", ".."):
        raise BadRequest("文档编号不合法")
    name = encode_id(doc_id)
    if len(name) > 200:
        raise BadRequest("文档编号太长")
    return data_dir(root) / col / (name + ".json")


def atomic_write(path, data):
    """先写同目录下的隐藏临时文件，再改名盖过去：读的人只会看到旧的或新的整份。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def read_doc(root, col, doc_id):
    try:
        with open(doc_path(root, col, doc_id), encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def write_doc(root, col, doc_id, obj):
    with _lock:
        atomic_write(doc_path(root, col, doc_id), _dump(obj))


def patch_doc(root, col, doc_id, delta):
    with _lock:
        cur = read_doc(root, col, doc_id) or {}
        cur.update(delta)
        atomic_write(doc_path(root, col, doc_id), _dump(cur))
        return cur


def delete_doc(root, col, doc_id):
    with _lock:
        try:
            doc_path(root, col, doc_id).unlink()
            return True
        except FileNotFoundError:
            return False


def _entries(root, col):
    """集合里规范命名的文档文件：[(编号, DirEntry)]，按编号排。"""
    if not COLLECTION.match(col):
        raise BadRequest("集合名只能用字母、数字、_、-")
    out = []
    try:
        it = os.scandir(data_dir(root) / col)
    except OSError:
        return out
    with it:
        for e in it:
            if e.name.startswith(".") or not e.name.endswith(".json") or not e.is_file():
                continue
            stem = e.name[:-5]
            try:
                doc_id = decode_id(stem)
            except UnicodeDecodeError:
                continue
            if doc_id and encode_id(doc_id) == stem:
                out.append((doc_id, e))
    out.sort(key=lambda x: x[0])
    return out


def list_docs(root, col, limit=None):
    out = []
    for doc_id, e in _entries(root, col):
        if limit is not None and len(out) >= limit:
            break
        try:
            with open(e.path, encoding="utf-8") as f:
                obj = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(obj, dict):
            out.append((doc_id, obj))
    return out


def col_etag(root, col, limit=None):
    h = hashlib.sha1(str(limit).encode())
    for _, e in _entries(root, col):
        try:
            st = e.stat()
        except OSError:
            continue
        h.update(f"{e.name}:{st.st_mtime_ns}:{st.st_size};".encode("utf-8", "surrogateescape"))
    return '"' + h.hexdigest()[:20] + '"'


# ---------- 上传 ----------

def safe_name(name, default):
    """去掉路径和危险字符，不留隐藏文件名，过长的截短。"""
    name = unicodedata.normalize("NFC", name or "").replace("\\", "/").split("/")[-1]
    name = "".join("_" if (ord(c) < 32 or c == "\x7f" or c in '<>:"|?*#^[]~') else c for c in name)
    name = re.sub(r"\s+", " ", name).strip().lstrip(".").strip().rstrip(". ")
    if not name:
        name = default
    stem, ext = os.path.splitext(name)
    if not stem or len(ext) > 12:
        stem, ext = name, ""
    while len((stem + ext).encode("utf-8")) > 160:
        stem = stem[:-1]
    if stem.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)\d", stem):
        stem = "_" + stem
    return stem + ext


def unique_path(folder, name):
    """重名时加序号：x.m4a、x 2.m4a、x 3.m4a……"""
    stem, ext = os.path.splitext(name)
    path, n = Path(folder) / name, 2
    while path.exists():
        path = Path(folder) / f"{stem} {n}{ext}"
        n += 1
    return path


def is_media(name):
    return os.path.splitext(name)[1].lstrip(".").lower() in AUDIO | VIDEO


def record_upload(root, kind, path, size):
    now = datetime.now().astimezone()
    doc_id = now.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    write_doc(root, "uploads", doc_id, {"kind": kind, "name": path.name, "path": path.relative_to(root).as_posix(),
                                        "size": size, "at": now.isoformat(timespec="seconds")})
    old = [d for d, _ in _entries(root, "uploads")][:-RECENT_KEEP]
    for d in old:
        delete_doc(root, "uploads", d)
    return doc_id


# ---------- HTTP ----------

class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, root, token=None):
        self.root = Path(root)
        self.token = token
        super().__init__(addr, Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SecondBrainDashboard/1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.route("GET")

    def do_PUT(self):
        self.route("PUT")

    def do_PATCH(self):
        self.route("PATCH")

    def do_DELETE(self):
        self.route("DELETE")

    def do_POST(self):
        self.route("POST")

    # ----- 回应 -----
    def send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=()):
        if self.command != "GET" and not self._body_read and (self.headers.get("Content-Length") or "0").strip() != "0":
            self.close_connection = True  # 请求体没读完，这条连接不能再用
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        if code != 304:
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if code != 304 and body:
            self.wfile.write(body)

    def send_json(self, obj, code=200, headers=()):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), headers=headers)

    def fail(self, code, msg):
        if self.path.startswith("/api/"):
            self.send_json({"error": msg}, code)
        else:
            self.send(code, (msg + "\n").encode("utf-8"), "text/plain; charset=utf-8")

    # ----- 检查 -----
    def host_ok(self):
        """只听本机时，Host 必须是本机地址，挡住借域名绕进来的网页。"""
        if self.server.token:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        return name.strip("[]") in ("127.0.0.1", "localhost", "::1")

    def origin_ok(self):
        """写数据的请求：带 Origin 的必须和本服务同源，挡住别的网站偷偷提交。"""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def token_ok(self, url):
        tok = self.server.token
        if not tok:
            return True
        given = (parse_qs(url.query).get("t") or [""])[0]
        if given and hmac.compare_digest(given.encode(), tok.encode()):
            if self.command == "GET" and not url.path.startswith("/api/"):
                # 网址里的令牌写成 cookie，再跳回不带令牌的网址
                rest = [(k, v) for k, vs in parse_qs(url.query).items() if k != "t" for v in vs]
                loc = url.path + ("?" + urlencode(rest) if rest else "")
                cookie = f"{COOKIE}={tok}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
                self.send(302, b"", headers=[("Location", loc), ("Set-Cookie", cookie)])
                return False
            return True
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie") or "")
        except http.cookies.CookieError:
            pass
        for cand in (jar[COOKIE].value if COOKIE in jar else "", self.headers.get("X-Token") or ""):
            if cand and hmac.compare_digest(cand.encode(), tok.encode()):
                return True
        self.fail(401, "需要令牌：用启动时打印的网址（带 ?t=）打开")
        return False

    # ----- 读请求体 -----
    def length(self):
        n = self.headers.get("Content-Length")
        if n is None:
            return None
        try:
            n = int(n)
        except ValueError:
            raise BadRequest("Content-Length 不对")
        if n < 0:
            raise BadRequest("Content-Length 不对")
        return n

    def read_json(self):
        n = self.length()
        if n is None:
            raise BadRequest("缺少 Content-Length")
        if n > MAX_JSON:
            raise BadRequest("内容太大")
        raw = self.rfile.read(n)
        self._body_read = True
        try:
            return json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            raise BadRequest("不是合法的 JSON")

    # ----- 路由 -----
    def route(self, method):
        self._body_read = False
        try:
            url = urlsplit(self.path)
            if not self.host_ok():
                return self.fail(403, "只接受本机地址")
            if method != "GET" and not self.origin_ok():
                return self.fail(403, "不接受别的网站发来的写入")
            if not self.token_ok(url):
                return
            path = url.path
            if method == "GET" and path in STATIC:
                return self.static(*STATIC[path])
            if method == "GET" and path == "/d3.min.js":
                return self.d3()
            parts = path.split("/")
            if len(parts) < 3 or parts[1] != "api":
                return self.fail(404, "没有这个地址")
            col = unquote(parts[2])
            if len(parts) == 3:
                if col == "config" and method == "GET":
                    cfg = read_config(self.server.root)
                    return self.send_json({"assistant_name": cfg["assistant_name"], "daily_time": cfg["daily_time"]})
                if col == "upload" and method == "POST":
                    return self.upload(url)
                if col == "note" and method == "POST":
                    return self.note()
                if method == "GET":
                    return self.list_col(col, url)
                return self.fail(405, "不支持这个操作")
            if len(parts) != 4:
                return self.fail(404, "没有这个地址")
            return self.one_doc(method, col, unquote(parts[3]))
        except BadRequest as e:
            self.fail(400, str(e))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            print(f"出错：{self.command} {self.path}：{e!r}", file=sys.stderr)
            try:
                self.close_connection = True
                self.fail(500, "服务出错了")
            except OSError:
                pass

    def static(self, name, ctype):
        try:
            body = (HERE / name).read_bytes()
        except OSError:
            return self.fail(404, f"找不到 {name}")
        self.send(200, body, ctype + "; charset=utf-8")

    def d3(self):
        # 画图库用库里 Obsidian 插件自带的那份，不用联网；没有就让页面去网上加载
        for p in (self.server.root / ".obsidian/plugins/thinking-map/d3.min.js", HERE.parents[1] / ".obsidian/plugins/thinking-map/d3.min.js"):
            if p.is_file():
                return self.send(200, p.read_bytes(), "text/javascript; charset=utf-8")
        self.fail(404, "没有 d3.min.js")

    def list_col(self, col, url):
        q = parse_qs(url.query)
        limit = None
        if q.get("limit"):
            try:
                limit = max(0, int(q["limit"][0]))
            except ValueError:
                raise BadRequest("limit 要是数字")
        etag = col_etag(self.server.root, col, limit)
        if self.headers.get("If-None-Match") == etag:
            return self.send(304, headers=[("ETag", etag)])
        docs = [{"id": i, "data": d} for i, d in list_docs(self.server.root, col, limit)]
        self.send_json({"docs": docs}, headers=[("ETag", etag)])

    def one_doc(self, method, col, doc_id):
        root = self.server.root
        doc_path(root, col, doc_id)  # 先校验
        if method == "GET":
            obj = read_doc(root, col, doc_id)
            return self.send_json({"id": doc_id, "data": obj}) if obj is not None else self.fail(404, "没有这个文档")
        if method == "DELETE":
            return self.send_json({"ok": True, "existed": delete_doc(root, col, doc_id)})
        if method in ("PUT", "PATCH"):
            body = self.read_json()
            if not isinstance(body, dict):
                raise BadRequest("内容要是一个 JSON 对象")
            if method == "PUT":
                write_doc(root, col, doc_id, body)
                return self.send_json({"ok": True})
            return self.send_json({"ok": True, "data": patch_doc(root, col, doc_id, body)})
        self.fail(405, "不支持这个操作")

    def upload(self, url):
        n = self.length()
        if n is None:
            return self.fail(411, "缺少 Content-Length")
        if n > MAX_UPLOAD:
            return self.fail(413, "文件超过 2GB")
        if n <= 0:
            return self.fail(400, "空文件")
        raw = self.headers.get("X-File-Name") or (parse_qs(url.query).get("name") or [""])[0]
        try:
            raw = raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        name = safe_name(unquote(raw), datetime.now().strftime("%Y-%m-%d %H%M 上传"))
        root = self.server.root
        media = is_media(name)
        folder = root / INBOX if media else root
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f".上传中-{uuid.uuid4().hex[:10]}.part"
        left = n
        try:
            with open(tmp, "wb") as f:
                while left:
                    buf = self.rfile.read(min(CHUNK, left))
                    if not buf:
                        break
                    f.write(buf)
                    left -= len(buf)
            self._body_read = True
            if left:
                tmp.unlink()
                self.close_connection = True
                return self.fail(400, "上传中断了")
            with _lock:
                final = unique_path(folder, name)
                os.replace(tmp, final)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        kind = "录音" if media else "文件"
        record_upload(root, kind, final, n)
        self.send_json({"ok": True, "kind": kind, "name": final.name, "path": final.relative_to(root).as_posix(), "size": n})

    def note(self):
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "json" in ctype:
            body = self.read_json()
            text = body.get("text") if isinstance(body, dict) else None
        else:
            length = self.length() or 0
            if length > MAX_JSON:
                raise BadRequest("内容太大")
            text = self.rfile.read(length).decode("utf-8", "replace")
            self._body_read = True
        if not isinstance(text, str) or not text.strip():
            raise BadRequest("没有内容")
        root = self.server.root
        stamp = datetime.now().strftime("%Y-%m-%d %H%M")
        with _lock:
            final = unique_path(root, f"{stamp} 随手记.md")
            atomic_write(final, text.strip() + "\n")
        record_upload(root, "随手记", final, final.stat().st_size)
        self.send_json({"ok": True, "kind": "随手记", "name": final.name, "path": final.relative_to(root).as_posix()})


def make_server(root, host="127.0.0.1", port=8765, token=None):
    return Server((host, port), root, token)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # 不真的发包，只为让系统选出局域网那块网卡
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def print_qr(url):
    try:
        import qrcode
    except ImportError:
        return
    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.print_ascii(invert=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="审批台本地服务")
    ap.add_argument("--lan", action="store_true", help="让同一个 Wi-Fi 下的手机也能打开（要带令牌）")
    ap.add_argument("--port", type=int, help="端口，默认读配置，没有就是 8765")
    ap.add_argument("--open", action="store_true", help="启动后打开浏览器")
    args = ap.parse_args(argv)
    root = vault_root()
    cfg = read_config(root)
    lan = args.lan or cfg["lan"]
    port = cfg["port"] if args.port is None else args.port
    token = load_token(root) if lan else None
    try:
        srv = make_server(root, "0.0.0.0" if lan else "127.0.0.1", port, token)
    except OSError as e:
        sys.exit(f"端口 {port} 用不了（{e.strerror or e}）。换一个：--port {port + 1}")
    port = srv.server_address[1]
    q = f"?t={token}" if token else ""
    local = f"http://127.0.0.1:{port}/{q}"
    print(f"审批台已启动，库在 {root}")
    print(f"  本机打开：{local}")
    if lan:
        ip = lan_ip()
        if ip:
            phone = f"http://{ip}:{port}/upload{q}"
            print(f"  手机打开：{phone}")
            print_qr(phone)
        else:
            print("  没找到局域网地址：先连上 Wi-Fi 再启动")
    print("  按 Ctrl+C 停止", flush=True)
    if args.open:
        threading.Timer(0.6, webbrowser.open, [local]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
