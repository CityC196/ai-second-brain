# /// script
# requires-python = ">=3.11"
# ///
"""可选：本地语义检索。用本机 Ollama 跑中文向量模型，索引存在 _系统/缓存/语义索引.sqlite。只用标准库。

先装好（见 ../references/语义检索.md）：Ollama，再 `ollama pull qwen3-embedding:0.6b`。

用法（在库根目录运行）：
  semantic.py index                 建索引或增量更新（只算改过的段落）
  semantic.py query "问题" [-k 8]    找意思最近的段落
  semantic.py status                看索引里有多少篇、多少段、用的什么模型
选项：--model 模型名（默认 qwen3-embedding:0.6b，也可以 bge-m3）；OLLAMA_HOST 环境变量改地址。
换模型后要 `index --rebuild`。笔记内容只发给本机的 Ollama，不出这台电脑。
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

sys.dont_write_bytecode = True  # 不在库里留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
from search import vault_root, walk  # noqa: E402  同一个文件夹里的关键词搜索，复用它的跳过规则

DEFAULT_MODEL = "qwen3-embedding:0.6b"
CHUNK = 600


def chunks(text: str, title: str) -> list[tuple[str, str]]:
    """按标题和段落切成 600 字左右的段，每段前面带上「文件名 › 标题」，返回 [(标题路径, 段落文本)]。"""
    text = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S)
    out, path, buf = [], [title], ""

    def flush():
        nonlocal buf
        if buf.strip():
            out.append((" › ".join(path), buf.strip()))
        buf = ""

    for para in re.split(r"\n\s*\n", text):
        m = re.match(r"^(#{1,6})\s+(.+)", para.strip())
        if m:
            flush()
            level = len(m[1])
            path = path[:level] + [m[2].strip()]
            para = para.strip()[m.end():].strip()
            if not para:
                continue
        while len(para) > CHUNK * 2:  # 特别长的段落硬切
            buf += para[:CHUNK]
            para = para[CHUNK:]
            flush()
        if len(buf) + len(para) > CHUNK:
            flush()
        buf += para + "\n\n"
    flush()
    return out


def ollama_embed(texts: list[str], model: str) -> list[list[float]]:
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    if not host.startswith("http"):
        host = "http://" + host
    req = urllib.request.Request(host.rstrip("/") + "/api/embed", data=json.dumps({"model": model, "input": texts}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read())["embeddings"]
    except OSError as e:
        raise SystemExit(f"连不上 Ollama（{host}）：{e}。先打开 Ollama，并 `ollama pull {model}`。") from e


def unit(v: list[float]) -> array.array:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", (x / n for x in v))


def query_text(q: str, model: str) -> str:
    if "qwen3-embedding" in model.lower():  # Qwen3-Embedding 建议查询句前加一句说明
        return f"Instruct: 根据问题找出个人笔记里能回答它的段落\nQuery: {q}"
    return q


class Index:
    def __init__(self, vault: Path, model: str, embed=ollama_embed, db: Path | None = None):
        self.vault, self.model, self.embed = vault, model, embed
        self.db_path = db or vault / "_系统" / "缓存" / "语义索引.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL);
            CREATE TABLE IF NOT EXISTS chunks (path TEXT, heading TEXT, text TEXT, hash TEXT, vec BLOB);
            CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);""")

    def update(self, rebuild: bool = False, batch: int = 16) -> tuple[int, int]:
        old_model = (self.db.execute("SELECT v FROM meta WHERE k='model'").fetchone() or [None])[0]
        if rebuild or (old_model and old_model != self.model):
            self.db.executescript("DELETE FROM files; DELETE FROM chunks;")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('model', ?)", (self.model,))
        seen, files_done, new_chunks = set(), 0, 0
        known = dict(self.db.execute("SELECT path, mtime FROM files"))
        cache = {h: v for h, v in self.db.execute("SELECT hash, vec FROM chunks")}
        for p in walk(self.vault, []):
            if p.suffix.lower() != ".md":
                continue
            rel = p.relative_to(self.vault).as_posix()
            seen.add(rel)
            mtime = p.stat().st_mtime
            if known.get(rel) == mtime:
                continue
            parts = chunks(p.read_text(encoding="utf-8", errors="replace"), p.stem)
            rows, todo = [], []
            for heading, text in parts:
                h = hashlib.sha1(f"{heading}\n{text}".encode()).hexdigest()
                rows.append([rel, heading, text, h, cache.get(h)])
                if cache.get(h) is None:
                    todo.append(len(rows) - 1)
            for i in range(0, len(todo), batch):
                idx = todo[i:i + batch]
                vecs = self.embed([f"{rows[k][1]}\n{rows[k][2]}" for k in idx], self.model)
                for k, v in zip(idx, vecs):
                    rows[k][4] = unit(v).tobytes()
                    cache[rows[k][3]] = rows[k][4]
                new_chunks += len(idx)
            self.db.execute("DELETE FROM chunks WHERE path=?", (rel,))
            self.db.executemany("INSERT INTO chunks VALUES (?,?,?,?,?)", rows)
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?,?)", (rel, mtime))
            self.db.commit()
            files_done += 1
        for rel in set(known) - seen:
            self.db.execute("DELETE FROM chunks WHERE path=?", (rel,))
            self.db.execute("DELETE FROM files WHERE path=?", (rel,))
        self.db.commit()
        return files_done, new_chunks

    def query(self, q: str, k: int = 8) -> list[dict]:
        qv = unit(self.embed([query_text(q, self.model)], self.model)[0])
        scored = []
        for path, heading, text, blob in self.db.execute("SELECT path, heading, text, vec FROM chunks"):
            v = array.array("f")
            v.frombytes(blob)
            if len(v) != len(qv):
                continue
            scored.append((sum(a * b for a, b in zip(qv, v)), path, heading, text))
        scored.sort(reverse=True)
        out, per_file = [], {}
        for s, path, heading, text in scored:
            if per_file.get(path, 0) >= 2:  # 同一篇最多两段，免得一篇刷屏
                continue
            per_file[path] = per_file.get(path, 0) + 1
            out.append({"分": round(s, 3), "文件": path, "链接": f"[[{Path(path).stem}]]", "位置": heading, "段落": text})
            if len(out) >= k:
                break
        return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地语义检索（可选）")
    ap.add_argument("cmd", choices=["index", "query", "status"])
    ap.add_argument("question", nargs="?")
    ap.add_argument("-k", type=int, default=8)
    ap.add_argument("--model", default=os.environ.get("SEMANTIC_MODEL", DEFAULT_MODEL))
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args(argv)
    idx = Index(vault_root(), a.model)
    if a.cmd == "index":
        f, c = idx.update(a.rebuild)
        print(f"索引更新好了：重算了 {f} 篇、{c} 段")
    elif a.cmd == "status":
        n_files = idx.db.execute("SELECT count(*) FROM files").fetchone()[0]
        n_chunks = idx.db.execute("SELECT count(*) FROM chunks").fetchone()[0]
        model = (idx.db.execute("SELECT v FROM meta WHERE k='model'").fetchone() or ["（还没建）"])[0]
        print(f"{n_files} 篇、{n_chunks} 段；模型 {model}；索引在 {idx.db_path}")
    else:
        if not a.question:
            ap.error("query 要给问题")
        for r in idx.query(a.question, a.k):
            one = re.sub(r"\s+", " ", r["段落"])
            print(f"{r['分']}  {r['链接']}  {r['位置']}\n    {one[:160]}{'…' if len(one) > 160 else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
