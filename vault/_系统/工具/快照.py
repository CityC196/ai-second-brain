"""给库里的文字文件打一次 git 快照：改错了能找回，能看每次整理改了什么。

历史放在库外（默认 ~/.ai-second-brain/历史/<库名>.git），库里没有 .git，不会被网盘同步，也不会被 Obsidian 当成笔记。
只跟踪文字文件（md、json、toml、py、canvas 等，单个 5MB 以内），录音、PDF 不进历史。

用法：
  快照.py "说明"            提交一次；没有改动就什么都不做
  快照.py git <参数…>       直接跑 git，例如：
                             git log --oneline -10
                             git diff HEAD~1 --stat
                             git checkout <提交> -- <文件>    把某个文件退回那一版
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from 公共 import VAULT, config

TEXT = ["*.md", "*.json", "*.jsonl", "*.toml", "*.py", "*.canvas", "*.txt", "*.csv", "*.js", "*.css", "*.html", "*.sh", "*.ps1", "*.yml", "*.yaml"]
EXCLUDE = "\n".join([
    "# 先全部忽略，再放回文字文件",
    "*", "!*/", *[f"!{p}" for p in TEXT],
    ".obsidian/workspace*", ".trash/", ".uv-cache/", ".workbuddy/", "_系统/缓存/", "_系统/录音/音频/", "录音收件箱/", ".DS_Store", "",
])


def git_dir() -> Path:
    d = config()["snapshot"].get("dir")
    return Path(d).expanduser() if d else Path.home() / ".ai-second-brain" / "历史" / f"{VAULT.name}.git"


def g(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", f"--git-dir={git_dir()}", f"--work-tree={VAULT}", *args], cwd=VAULT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=check)


def ensure() -> bool:
    """没有历史库就建一个。git 没装时返回 False。"""
    gd = git_dir()
    try:
        if not gd.exists():
            gd.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", str(gd)], check=True, capture_output=True)
            g("config", "core.bare", "false")
            g("config", "core.quotepath", "false")
            g("config", "user.name", "第二大脑快照")
            g("config", "user.email", "snapshot@localhost")
        (gd / "info").mkdir(exist_ok=True)
        (gd / "info" / "exclude").write_text(EXCLUDE, encoding="utf-8")
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def commit(msg: str) -> str | None:
    """提交一次，返回提交号；没有改动返回当前提交号；git 用不了返回 None。"""
    if not ensure():
        return None
    g("add", "-A")
    # 太大的文字文件不进历史
    for line in g("diff", "--cached", "--name-only", "-z").stdout.split("\0"):
        if line and (VAULT / line).is_file() and (VAULT / line).stat().st_size > 5 * 1024 * 1024:
            g("rm", "--cached", "-q", "--", line)
    if g("diff", "--cached", "--quiet").returncode != 0:
        from 公共 import now
        g("commit", "-q", "-m", f"{msg} {now()}")
    head = g("rev-parse", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else None


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "git":
        if not ensure():
            print("快照：git 用不了，先装 git")
            return 1
        p = g(*sys.argv[2:])
        sys.stdout.write(p.stdout + p.stderr)
        return p.returncode
    before = g("rev-parse", "HEAD").stdout.strip() if git_dir().exists() else ""
    head = commit(sys.argv[1] if len(sys.argv) > 1 else "快照")
    if head is None:
        print("快照：git 用不了，跳过（装上 git 才有历史）")
    elif head == before:
        print("快照：没有改动")
    else:
        n = len([x for x in g("diff", "--name-only", f"{before}..{head}" if before else head).stdout.splitlines() if x])
        print(f"快照：{g('log', '--oneline', '-1').stdout.strip()}（{n} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
