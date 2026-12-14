"""让各个 AI 工具都能找到库里的技能。

技能的正本在两处：`_系统/技能/`（框架自带的）和 `做法库/`（用户自己的，同名时用户的优先）。
各家工具在项目里找技能的目录不一样，本脚本在每个目录里给每个技能建一个链接指向正本（各家文档支持的是「技能文件夹是链接」，
不是整个目录是链接）：
  .agents/skills    Codex、Grok Build（原 Cursor）、Antigravity（原 Gemini CLI）、Kimi Code、Copilot、OpenCode
  .claude/skills    Claude Code（它不读 .agents/skills）
  .qwen/skills、.codebuddy/skills、.workbuddy/skills、.grok/skills    装了这些工具才建
新建了技能、升级了框架之后跑一次；重复跑没关系。

用法：链接技能.py          建链接
      链接技能.py --卸      拆掉这些链接（正本不动）
      链接技能.py --看      列出现在有哪些技能
Windows 上目录链接用 junction，不需要管理员权限；实在建不了就复制一份（改正本后要重跑）。
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from 公共 import SYS, VAULT

ALWAYS = [".agents/skills", ".claude/skills"]
OPTIONAL = {".qwen/skills": "qwen", ".codebuddy/skills": "codebuddy", ".workbuddy/skills": "workbuddy", ".grok/skills": "grok"}
SOURCES = [SYS / "技能", VAULT / "做法库"]  # 后面的覆盖前面的
MARK = ".由链接技能.py建的"


def skills() -> dict[str, Path]:
    found = {}
    for src in SOURCES:
        if src.exists():
            for d in sorted(src.iterdir()):
                if d.is_dir() and (d / "SKILL.md").exists():
                    found[d.name] = d
    return found


def tool_present(name: str) -> bool:
    if shutil.which(name) or (Path.home() / f".{name}").exists():
        return True
    return name == "workbuddy" and any(p.exists() for p in [Path("/Applications/WorkBuddy.app"), Path.home() / "AppData/Local/Programs/WorkBuddy"])


def targets() -> list[Path]:
    dirs = ALWAYS + [d for d, tool in OPTIONAL.items() if tool_present(tool) or (VAULT / d).exists()]
    return [VAULT / d for d in dirs]


def is_link(p: Path) -> bool:
    if p.is_symlink():
        return True
    if platform.system() == "Windows" and p.is_dir():
        try:
            return bool(os.readlink(p))
        except (OSError, ValueError):
            return False
    return False


def remove_link(p: Path) -> None:
    if p.is_symlink():
        p.unlink()
    elif is_link(p):
        os.rmdir(p)  # Windows junction
    elif p.is_dir() and (p / MARK).exists():
        shutil.rmtree(p)  # 当初是复制过来的


def link(target: Path, at: Path) -> str:
    if at.exists() or at.is_symlink():
        if is_link(at) or (at / MARK).exists():
            remove_link(at)
        else:
            return "同名的真实文件夹，没动"
    try:
        at.symlink_to(os.path.relpath(target, at.parent), target_is_directory=True)
        return "链接"
    except OSError:
        if platform.system() == "Windows":
            if subprocess.run(["cmd", "/c", "mklink", "/J", str(at), str(target)], capture_output=True).returncode == 0:
                return "junction"
        shutil.copytree(target, at)
        (at / MARK).write_text("这是复制品，正本在 " + str(target), encoding="utf-8")
        return "复制"


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    want = skills()
    if arg == "--看":
        for name, p in want.items():
            print(f"{name:20} {p.relative_to(VAULT).as_posix()}")
        return 0
    for d in targets():
        if arg != "--卸":
            d.mkdir(parents=True, exist_ok=True)
        if not d.exists():
            continue
        for p in list(d.iterdir()):  # 先拆掉旧链接（正本没了的、或者卸载）
            if (arg == "--卸" or p.name not in want) and (is_link(p) or (p / MARK).exists()):
                remove_link(p)
        if arg == "--卸":
            continue
        kinds: dict[str, int] = {}
        for name, src in want.items():
            k = link(src, d / name)
            kinds[k] = kinds.get(k, 0) + 1
        print(f"{d.relative_to(VAULT).as_posix():20} " + "，".join(f"{k} {v} 个" for k, v in kinds.items()))
    print("技能链接拆掉了" if arg == "--卸" else f"一共 {len(want)} 个技能")
    return 0


if __name__ == "__main__":
    sys.exit(main())
