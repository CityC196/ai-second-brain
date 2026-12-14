# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["olefile>=0.47", "xlrd>=2.0", "mobi>=0.3"]
# ///
"""convert.py 转不了的，换别的办法补成文字：老 Office 和 WPS 格式、ODF、RTF、MHTML、Kindle 电子书、扫描件 PDF，都不行再用 LibreOffice。

用法（在库根目录运行；第一次 uv 会自动装依赖，几 MB）：
  uv run _系统/技能/doc-to-md/scripts/fallback.py <文件> [--out <md>]
  uv run _系统/技能/doc-to-md/scripts/fallback.py --清单 <json>    json 是 [[原文件, 输出文件], …]，每个打一行 RESULT {…}

按顺序试，前一个成了就不往下：
  1. 看文件里面是什么，不看扩展名：OLE 复合文档里有 WordDocument 流 → 照 Word 97–2003 的格式读文字（.doc、.wps）；
     有 PowerPoint Document 流 → 读幻灯片里的文字（.ppt、.dps）；有 Workbook / Book 流 → xlrd 读表格（.xls、.et）；
     zip 里是 word/、ppt/、xl/ → 读 OOXML；zip 里有 content.xml → 读 ODF（.odt .ods .odp）。
  2. RTF、MHTML：标准库读（RTF 认 \\ansicpg 的代码页，GBK 的中文也对）。
  3. .mobi .azw .azw3（没加密的）：mobi 包解开再读。
  4. PDF 没有文字层（扫描件）：交给同目录的 ocr_pdf.py 一页页认字（第一次要装约 200MB 的 OCR 依赖）。
  5. 都不行、本机装了 LibreOffice：转成 docx、xlsx、pptx 再读（Apple 的 Pages、Keynote、Numbers 也靠它）。
退出码：单个文件 0 转好了，1 没转成；--清单 恒为 0。
"""
from __future__ import annotations

import argparse
import email
import html
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from convert import epub_to_md, fix_cjk, html_to_md  # noqa: E402  同目录的 convert.py，顶层只用标准库

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
WRITER = {".doc", ".wps", ".rtf", ".odt", ".pages", ".wpt", ".dot"}
CALC = {".xls", ".et", ".ods", ".numbers", ".ett", ".xlt"}
IMPRESS = {".ppt", ".dps", ".odp", ".key", ".pps", ".dpt", ".pot"}


class Fail(Exception):
    """这个办法转不了，换下一个。"""


# ---------- Word 97–2003（.doc、.wps）----------

def doc_text(word: bytes, table0: bytes | None, table1: bytes | None) -> str:
    """按 [MS-DOC] 的分段表（piece table）拼出正文。word 是 WordDocument 流，table0/1 是 0Table、1Table 流。"""
    if len(word) < 0x200 or struct.unpack_from("<H", word, 0)[0] != 0xA5EC:
        raise Fail("不是 Word 97 以后的格式")
    flags = struct.unpack_from("<H", word, 0x0A)[0]
    if flags & 0x0100:
        raise Fail("文档加了密码")
    table = table1 if flags & 0x0200 else table0
    if not table:
        raise Fail("缺表格流")
    csw = struct.unpack_from("<H", word, 32)[0]
    pos = 34 + csw * 2
    cslw = struct.unpack_from("<H", word, pos)[0]
    pos += 2 + cslw * 4 + 2  # 跳过 fibRgLw 和 cbRgFcLcb
    fc_clx, lcb_clx = struct.unpack_from("<II", word, pos + 33 * 8)
    clx = table[fc_clx:fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc：格式信息，跳过
        i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise Fail("找不到分段表")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    out = []
    for k in range(n):
        fc = struct.unpack_from("<I", plc, (n + 1) * 4 + k * 8 + 2)[0]
        count = cps[k + 1] - cps[k]
        if fc & 0x40000000:  # 压缩的：一个字节一个字
            start = (fc & 0x3FFFFFFF) // 2
            out.append(word[start:start + count].decode("cp1252", "replace"))
        else:
            out.append(word[fc:fc + count * 2].decode("utf-16-le", "replace"))
    return clean_doc("".join(out))


def clean_doc(t: str) -> str:
    res, depth = [], 0
    hide = []  # 每层域代码：分隔符之前是指令（不要），之后是显示的结果
    for ch in t:
        if ch == "\x13":
            hide.append(True)
            continue
        if ch == "\x14":
            if hide:
                hide[-1] = False
            continue
        if ch == "\x15":
            if hide:
                hide.pop()
            continue
        if any(hide):
            continue
        if ch in "\r\x0b\x0c":
            res.append("\n")
        elif ch == "\x07":
            res.append("\t")
        elif ch == "\t" or ord(ch) >= 0x20:
            res.append(ch)
    text = "".join(res)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


# ---------- PowerPoint 97–2003（.ppt、.dps）----------

MASTER = re.compile(r"^(单击此处编辑母版|单击此处添加|Click to edit Master|Click to add|第[二三四五]级|Second level|Third level|Fourth level|Fifth level)")


def ppt_text(stream: bytes) -> str:
    """把 PowerPoint Document 流里所有文字记录（TextCharsAtom、TextBytesAtom）按出现顺序拼起来，去掉重复和母版提示语。"""
    blocks: list[str] = []

    def walk(buf: bytes, start: int, end: int, depth: int = 0) -> None:
        i = start
        while i + 8 <= end:
            ver_inst, rtype, rlen = struct.unpack_from("<HHI", buf, i)
            body = i + 8
            if body + rlen > end:
                break
            if (ver_inst & 0xF) == 0xF and depth < 32:
                walk(buf, body, body + rlen, depth + 1)
            elif rtype == 0x0FA0:
                blocks.append(buf[body:body + rlen].decode("utf-16-le", "replace"))
            elif rtype == 0x0FA8:
                blocks.append(buf[body:body + rlen].decode("latin-1"))
            i = body + rlen

    walk(stream, 0, len(stream))
    seen, out = set(), []
    for b in blocks:
        b = b.replace("\r", "\n").replace("\x0b", "\n").strip()
        if b and b not in seen and not MASTER.match(b) and not re.fullmatch(r"[\W_]{1,3}", b):  # 「*」这类页码占位
            seen.add(b)
            out.append(b)
    if not out:
        raise Fail("幻灯片里没读出文字")
    return "\n\n".join(out)


# ---------- 表格 ----------

def xls_text(data: bytes) -> str:
    try:
        import xlrd
    except ImportError as e:
        raise Fail(f"没装 xlrd：{e}")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as e:
        raise Fail(f"xlrd 读不了：{e}")
    parts = []
    for sh in book.sheets():
        rows = []
        for r in range(min(sh.nrows, 5000)):
            vals = [cell_str(v) for v in sh.row_values(r)]
            if any(vals):
                rows.append(" | ".join(vals))
        if rows:
            parts.append(f"## {sh.name}\n\n" + "\n".join(rows))
    return "\n\n".join(parts)


def cell_str(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


# ---------- OOXML、ODF（zip 里的 XML，标准库读）----------

def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def ooxml_paras(root) -> list[str]:
    """Word、PowerPoint 的段落（w:p、a:p）：只拼 t 元素的字，tab 和换行照留；域代码、删除的修订不要。"""
    out = []
    for el in root.iter():
        if local(el.tag) != "p":
            continue
        buf = []
        for x in el.iter():
            t = local(x.tag)
            if t == "t" and x.text:
                buf.append(x.text)
            elif t == "tab":
                buf.append("\t")
            elif t in ("br", "cr"):
                buf.append("\n")
        line = "".join(buf).strip()
        if line:
            out.append(line)
    return out


def odf_paras(root) -> list[str]:
    return [line for el in root.iter() if local(el.tag) in ("p", "h") and (line := "".join(el.itertext()).strip())]


def zip_text(z: zipfile.ZipFile) -> str:
    names = z.namelist()
    if "word/document.xml" in names:
        return "\n".join(ooxml_paras(ET.fromstring(z.read("word/document.xml"))))
    if any(n.startswith("ppt/slides/slide") for n in names):
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
        return "\n\n".join(f"## 第 {i} 页\n" + "\n".join(ooxml_paras(ET.fromstring(z.read(n)))) for i, n in enumerate(slides, 1))
    if "xl/workbook.xml" in names:
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")):
                shared.append("".join(x.text or "" for x in si.iter() if local(x.tag) == "t"))
        parts = []
        for n in sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)):
            rows = []
            for row in ET.fromstring(z.read(n)).iter():
                if local(row.tag) != "row":
                    continue
                vals = []
                for c in row:
                    v = next((x.text for x in c.iter() if local(x.tag) in ("v", "t") and x.text), "")
                    vals.append(shared[int(v)] if c.get("t") == "s" and v.isdigit() and int(v) < len(shared) else v)
                if any(vals):
                    rows.append(" | ".join(vals))
            parts.append("\n".join(rows))
        return "\n\n".join(p for p in parts if p)
    if "content.xml" in names:  # ODF
        return "\n".join(odf_paras(ET.fromstring(z.read("content.xml"))))
    raise Fail("zip 里不是 Office 或 ODF 文档")


# ---------- RTF、MHTML ----------

SKIP_DEST = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "headerl", "headerr",
             "footerl", "footerr", "listtable", "listoverridetable", "rsidtbl", "themedata", "datastore", "latentstyles",
             "xmlnstbl", "generator", "filetbl", "revtbl", "pgdsctbl", "mmathPr", "colorschememapping"}


RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)", re.S)


def rtf_text(data: bytes) -> str:
    s = data.decode("latin-1")
    if not s.startswith("{\\rtf"):
        raise Fail("不是 RTF")
    m = re.search(r"\\ansicpg(\d+)", s)
    cp = f"cp{m.group(1)}" if m else "cp1252"
    try:
        "".encode(cp)
    except LookupError:
        cp = "cp1252"
    out, pending = [], bytearray()
    stack, skip, uc, skip_n = [], False, 1, 0

    def flush():
        if pending:
            out.append(pending.decode(cp, "replace"))
            pending.clear()

    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "{":
            stack.append((skip, uc))
            i += 1
        elif ch == "}":
            flush()
            skip, uc = stack.pop() if stack else (False, 1)
            i += 1
        elif ch == "\\":
            m = RTF_TOKEN.match(s, i)
            if not m:
                i += 1
                continue
            i = m.end()
            word, arg, hexv, sym = m.groups()
            if hexv is not None:
                if skip_n:
                    skip_n -= 1
                elif not skip:
                    pending.append(int(hexv, 16))
                continue
            flush()
            if sym is not None:
                if sym == "*":
                    skip = True
                elif not skip and sym in "\\{}":
                    out.append(sym)
                elif not skip and sym == "~":
                    out.append(" ")
                elif not skip and sym in "\r\n":  # 反斜杠加换行 = 换段（Mac 存的 RTF 常这样）
                    out.append("\n")
                continue
            if word in SKIP_DEST:
                skip = True
            elif word == "uc":
                uc = int(arg or 1)
            elif word == "u" and not skip:
                out.append(chr(int(arg) % 65536))
                skip_n = uc
            elif skip:
                pass
            elif word in ("par", "line", "row", "sect", "page"):
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append("\t")
        else:
            if ch not in "\r\n":
                if skip_n:
                    skip_n -= 1
                elif not skip and ord(ch) > 127:  # 没转义的高位字节：按代码页拼字
                    pending.append(ord(ch))
                elif not skip:
                    flush()
                    out.append(ch)
            i += 1
    flush()
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def mhtml_text(data: bytes) -> str:
    msg = email.message_from_bytes(data)
    for part in msg.walk():
        if part.get_content_type() in ("text/html", "text/plain"):
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
            return html_to_md(text) if part.get_content_type() == "text/html" else text
    raise Fail("MHTML 里没有网页正文")


# ---------- Kindle 电子书 ----------

def mobi_text(path: Path) -> str:
    try:
        import mobi
    except ImportError as e:
        raise Fail(f"没装 mobi：{e}")
    try:
        tmp, out = mobi.extract(str(path))
    except Exception as e:
        raise Fail(f"解不开（有 DRM 的 Kindle 书读不了）：{e}")
    try:
        out = Path(out)
        if out.suffix.lower() == ".epub":
            return epub_to_md(out)
        if out.suffix.lower() in (".html", ".htm"):
            return html_to_md(out.read_text(encoding="utf-8", errors="replace"))
        raise Fail(f"解出来是 {out.suffix}，读不了")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- 扫描件、LibreOffice ----------

def ocr_pdf(path: Path) -> str:
    script = Path(__file__).with_name("ocr_pdf.py")
    if not shutil.which("uv"):
        raise Fail("没装 uv，做不了 OCR")
    r = subprocess.run(["uv", "run", "--quiet", str(script), str(path)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=3600)
    if r.returncode != 0 or not r.stdout.strip():
        raise Fail(f"OCR 没成：{(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def soffice() -> str | None:
    for c in (shutil.which("soffice"), shutil.which("libreoffice"), "/Applications/LibreOffice.app/Contents/MacOS/soffice",
              r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if c and Path(c).exists():
            return c
    return None


def libreoffice_text(path: Path) -> str:
    exe = soffice()
    if not exe:
        raise Fail("没装 LibreOffice")
    ext = path.suffix.lower()
    target = "xlsx" if ext in CALC else "pptx" if ext in IMPRESS else "docx"
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / ("in" + ext)
        shutil.copy2(path, src)  # 复制一份：原文件不动，文件名里的怪字符也不影响
        profile = Path(td) / "profile"
        cmd = [exe, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore", "--convert-to", target,
               "--outdir", str(Path(td) / "out"), str(src)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired:
            raise Fail("LibreOffice 转了 3 分钟还没完")
        out = Path(td) / "out" / f"in.{target}"
        if not out.exists():
            raise Fail("LibreOffice 也没转成（文件可能坏了或加了密码）")
        with zipfile.ZipFile(out) as z:
            return zip_text(z)


# ---------- 总入口 ----------

def extract(path: Path) -> tuple[str, str]:
    """返回 (文字, 用的办法)。全都不行时抛 Fail，带上每个办法的原因。"""
    ext = path.suffix.lower()
    data = path.read_bytes() if path.is_file() else b""
    tried = []

    def attempt(name, fn):
        try:
            text = fn()
            if text and text.strip():
                return text
            tried.append(f"{name}：没读出字")
        except Fail as e:
            tried.append(f"{name}：{e}")
        except Exception as e:  # 文件坏了之类，换下一个办法
            tried.append(f"{name}：{type(e).__name__}: {e}")
        return None

    if data.startswith(OLE_MAGIC):
        import olefile
        try:
            ole = olefile.OleFileIO(io.BytesIO(data))
            streams = {"/".join(x) for x in ole.listdir()}
            if "WordDocument" in streams:
                rd = lambda n: ole.openstream(n).read() if n in streams else None
                if (t := attempt("按 Word 97 格式读", lambda: doc_text(rd("WordDocument"), rd("0Table"), rd("1Table")))):
                    return t, "按 Word 97 格式读"
            if "PowerPoint Document" in streams:
                if (t := attempt("按 PowerPoint 97 格式读", lambda: ppt_text(ole.openstream("PowerPoint Document").read()))):
                    return t, "按 PowerPoint 97 格式读"
            if "Workbook" in streams or "Book" in streams:
                if (t := attempt("xlrd", lambda: xls_text(data))):
                    return t, "xlrd"
            if "EncryptedPackage" in streams:
                tried.append("文件加了密码")
        except OSError as e:
            tried.append(f"OLE：{e}")
    elif data.startswith(b"PK"):
        def zt():
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                return zip_text(z)
        if (t := attempt("读 zip 里的 XML", zt)):
            return t, "读 zip 里的 XML"
    elif data.lstrip()[:5] == b"{\\rtf":
        if (t := attempt("读 RTF", lambda: rtf_text(data))):
            return t, "读 RTF"
    elif ext in (".mhtml", ".mht"):
        if (t := attempt("读 MHTML", lambda: mhtml_text(data))):
            return t, "读 MHTML"
    elif ext in (".mobi", ".azw", ".azw3", ".prc"):
        if (t := attempt("mobi", lambda: mobi_text(path))):
            return t, "mobi"
    elif ext == ".pdf":
        if (t := attempt("OCR", lambda: ocr_pdf(path))):
            return t, "OCR"
        raise Fail("；".join(tried))  # PDF 交给 LibreOffice 也没用
    if (t := attempt("LibreOffice", lambda: libreoffice_text(path))):
        return t, "LibreOffice"
    raise Fail("；".join(tried) or "没有能用的办法")


def one(src: Path, dest: Path) -> dict:
    res = {"src": str(src), "ok": False, "chars": 0, "warn": [], "err": "", "tool": ""}
    try:
        text, tool = extract(src)
        text = fix_cjk(text)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text.strip() + "\n", encoding="utf-8")
        res.update(ok=True, chars=len(re.sub(r"\s+", "", text)), tool=tool)
        if tool == "OCR":
            res["warn"] = ["是 OCR 认出来的字，个别字可能认错"]
    except Fail as e:
        res["err"] = str(e)[:400]
        if "没装 LibreOffice" in res["err"]:
            res["err"] += "（装了 LibreOffice 再跑一次能补上）"
    except Exception as e:
        res["err"] = f"{type(e).__name__}: {str(e)[:200]}"
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="convert.py 转不了的文件换办法补转成文字")
    ap.add_argument("file", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--清单", dest="batch")
    a = ap.parse_args(argv)
    if a.batch:
        for src, dest in json.loads(Path(a.batch).read_text(encoding="utf-8")):
            print("RESULT " + json.dumps(one(Path(src), Path(dest)), ensure_ascii=False), flush=True)
        return 0
    if not a.file:
        ap.error("要给一个文件，或用 --清单")
    src = Path(a.file)
    dest = Path(a.out) if a.out else src.with_name(f"{src.stem}（全文）.md")
    r = one(src, dest)
    if r["ok"]:
        print(f"全文：{dest}（{r['chars']} 字，用 {r['tool']}）")
        for w in r["warn"]:
            print(f"提醒：{w}")
        return 0
    print(f"没转成：{r['err']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
