# /// script
# requires-python = ">=3.11"
# ///
"""把文件夹列成「AI 不读」：记进 我的规则.md，并写进几家 AI 工具认的忽略配置。只用标准库。

用法（在库根目录运行；只在用户说要时用，先 --dry-run 给用户看）：
  ai_ignore.py show                      列出现在「AI 不读」的文件夹，和各工具配好了没有
  ai_ignore.py add 个人资料/原件 [--dry-run]
  ai_ignore.py remove 个人资料/原件 [--dry-run]

写到哪：
  我的规则.md「## AI 不读」   所有工具都会读这份规则（靠 AI 自觉）
  .claude/settings.json      Claude Code：permissions.deny 里加 Read(./文件夹/**)
  .cursorignore              Cursor
  .geminiignore              Gemini CLI
其他工具（Codex 等）目前没有按文件夹禁读的设置，只靠规则。忽略配置挡得住工具自己的读文件，
挡不住 AI 跑 cat 这类命令：真正要紧的东西放库外，或加密。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

SECTION = "## AI 不读"
NOTE = "下面的文件夹 AI 不打开、不读、不搜；要用里面的东西时我自己拿出来。"


def vault_root() -> Path:
    if os.environ.get("VAULT"):
        return Path(os.environ["VAULT"]).resolve()
    here = Path(__file__).resolve().parents[4]
    if (here / "_系统").is_dir():
        return here
    return Path.cwd().resolve()


def norm(folder: str) -> str:
    f = folder.replace("\\", "/").strip().strip("/")
    if not f or f.startswith("..") or "/../" in f or Path(f).is_absolute():
        raise SystemExit("只能写库里的文件夹，用相对库根目录的路径，例如 个人资料/原件")
    return f


def rules_list(text: str) -> list[str]:
    out, inside = [], False
    for ln in text.split("\n"):
        if ln.startswith("## "):
            inside = ln.strip() == SECTION
            continue
        m = re.match(r"^\s*-\s*`?([^`（(#]+?)`?\s*(?:[（(#].*)?$", ln) if inside else None
        if m and m[1].strip():
            out.append(m[1].strip().strip("/"))
    return out


def rules_edit(text: str, folder: str, add: bool) -> str:
    lines = text.rstrip("\n").split("\n") if text.strip() else ["# 我的规则"]
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == SECTION)
    except StopIteration:
        if not add:
            return text
        lines += ["", SECTION, "", NOTE, ""]
        start = len(lines) - 4
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = lines[start + 1:end]
    item = re.compile(r"^\s*-\s*`?" + re.escape(folder) + r"/?`?\s*(?:[（(#].*)?$")
    has = any(item.match(ln) for ln in body)
    if add and not has:
        while body and not body[-1].strip():
            body.pop()
        body += [f"- `{folder}/`", ""]
    elif not add and has:
        body = [ln for ln in body if not item.match(ln)]
    return "\n".join(lines[:start + 1] + body + lines[end:]).rstrip("\n") + "\n"


def ignore_file_edit(text: str, folder: str, add: bool) -> str:
    pat = folder + "/"
    lines = [ln for ln in text.split("\n")] if text else []
    has = any(ln.strip() in (pat, folder, "/" + pat) for ln in lines)
    if add and not has:
        if lines and lines[-1] == "":
            lines.pop()
        lines += [pat, ""]
    elif not add:
        lines = [ln for ln in lines if ln.strip() not in (pat, folder, "/" + pat)]
    return "\n".join(lines)


def claude_edit(text: str, folder: str, add: bool) -> str:
    data = json.loads(text) if text.strip() else {}
    perms = data.setdefault("permissions", {})
    deny = perms.setdefault("deny", [])
    rule = f"Read(./{folder}/**)"
    if add and rule not in deny:
        deny.append(rule)
    elif not add and rule in deny:
        deny.remove(rule)
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


TARGETS = {
    "我的规则.md": rules_edit,
    ".claude/settings.json": claude_edit,
    ".cursorignore": ignore_file_edit,
    ".geminiignore": ignore_file_edit,
}


def plan(vault: Path, folder: str, add: bool) -> list[tuple[Path, str, str]]:
    changes = []
    for rel, fn in TARGETS.items():
        p = vault / rel
        old = p.read_text(encoding="utf-8") if p.exists() else ""
        try:
            new = fn(old, folder, add)
        except json.JSONDecodeError:
            print(f"{rel} 不是合法的 JSON，跳过；请手动在 permissions.deny 里加 Read(./{folder}/**)")
            continue
        if new != old:
            changes.append((p, old, new))
    return changes


def show(vault: Path) -> None:
    rp = vault / "我的规则.md"
    folders = rules_list(rp.read_text(encoding="utf-8")) if rp.exists() else []
    if not folders:
        print("还没有「AI 不读」的文件夹")
        return
    for f in folders:
        status = []
        for rel, fn in list(TARGETS.items())[1:]:
            p = vault / rel
            old = p.read_text(encoding="utf-8") if p.exists() else ""
            try:
                status.append(f"{rel} {'有' if fn(old, f, True) == old else '没有'}")
            except json.JSONDecodeError:
                status.append(f"{rel} 读不了")
        print(f"{f}/：" + "，".join(status) + ("" if (vault / f).exists() else "（这个文件夹现在不存在）"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AI 不读的文件夹")
    ap.add_argument("cmd", choices=["show", "add", "remove"])
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    vault = vault_root()
    if a.cmd == "show":
        show(vault)
        return 0
    if not a.folder:
        ap.error("要给文件夹")
    folder = norm(a.folder)
    changes = plan(vault, folder, a.cmd == "add")
    if not changes:
        print("不用改，已经是这样了")
        return 0
    for p, old, new in changes:
        print(f"{'会改' if a.dry_run else '改了'}：{p.relative_to(vault).as_posix()}")
        if not a.dry_run:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(new, encoding="utf-8")
    if not a.dry_run:
        print("Codex 等没有禁读设置的工具只靠 我的规则.md；改完重开一次 AI 工具才生效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
