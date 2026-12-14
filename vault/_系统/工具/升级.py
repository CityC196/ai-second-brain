"""升级框架：只换规则、脚本、技能、审批台这些「框架文件」，笔记和你的设置一概不动。

用法：
  升级.py            拉最新版，列出要变的文件，确认后升级
  升级.py --看看      只列出要变的，不动
  升级.py --是        不问，直接升级（计划任务里用）

框架的最新版放在 ~/.ai-second-brain/框架（安装时 git clone 的；没有 git 就下载压缩包）。
升级前先打快照；你改过的框架文件，旧的那份另存成「原名.我改过的.md」，并在日志里提醒。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

import 快照
from 公共 import SYS, VAULT, log

HOME = Path.home() / ".ai-second-brain"
SRC = HOME / "框架"
REPOS = ["https://github.com/CityC196/ai-second-brain.git"]
ZIPS = ["https://github.com/CityC196/ai-second-brain/archive/refs/heads/main.zip"]
# 框架拥有的路径：升级时整份换成新版
OWNED = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "_系统/规则", "_系统/工具", "_系统/技能", "_系统/审批台", "_系统/录音/转写.py", "_系统/录音/引擎", "_系统/录音/说明.md",
         "_系统/VERSION", "_系统/配置.模板.toml", ".obsidian/plugins/thinking-map"]
MANIFEST = SYS / "框架清单.json"  # 上次装的每个框架文件的哈希，用来看出你改过哪些


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def files_under(root: Path) -> dict[str, Path]:
    out = {}
    for rel in OWNED:
        p = root / rel
        if p.is_file():
            out[rel] = p
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store":
                    out[f.relative_to(root).as_posix()] = f
    return out


def fetch() -> Path:
    """拿到最新版的 vault/ 目录。"""
    if (SRC / ".git").exists():
        subprocess.run(["git", "-C", str(SRC), "pull", "-q", "--ff-only"], check=False)
        return SRC / "vault"
    for url in REPOS:
        if shutil.which("git") and subprocess.run(["git", "clone", "-q", "--depth", "1", url, str(SRC)]).returncode == 0:
            return SRC / "vault"
    for url in ZIPS:
        try:
            tmp = HOME / "下载.zip"
            HOME.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(url, tmp)
            with zipfile.ZipFile(tmp) as z:
                top = z.namelist()[0].split("/")[0]
                z.extractall(HOME)
            if SRC.exists():
                shutil.rmtree(SRC)
            (HOME / top).rename(SRC)
            tmp.unlink()
            return SRC / "vault"
        except OSError:
            continue
    raise SystemExit("拿不到最新版：GitHub 连不上。")


def plan(new_root: Path) -> tuple[list, list, list, list]:
    new, old = files_under(new_root), files_under(VAULT)
    known = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    add = sorted(k for k in new if k not in old)
    change = sorted(k for k in new if k in old and sha(new[k]) != sha(old[k]))
    remove = sorted(k for k in old if k not in new and k in known)  # 只删框架自己装过的，你自己加的不动
    mine = sorted(k for k in change + remove if k in known and known[k] != sha(old[k]))
    return add, change, remove, mine


def main() -> int:
    args = set(sys.argv[1:])
    new_root = fetch()
    ver_new = (new_root / "_系统/VERSION").read_text(encoding="utf-8").strip() if (new_root / "_系统/VERSION").exists() else "?"
    ver_old = (SYS / "VERSION").read_text(encoding="utf-8").strip() if (SYS / "VERSION").exists() else "?"
    add, change, remove, mine = plan(new_root)
    if not (add or change or remove):
        print(f"已经是最新版（{ver_old}）")
        return 0
    print(f"从 {ver_old} 升到 {ver_new}：新增 {len(add)} 个、更新 {len(change)} 个、去掉 {len(remove)} 个框架文件")
    for k in mine:
        print(f"  你改过：{k}（旧的会另存一份）")
    if "--看看" in args:
        return 0
    if "--是" not in args and input("现在升级吗？[y/N] ").strip().lower() not in ("y", "yes", "是"):
        return 0
    快照.commit(f"升级前 {ver_old}")
    for k in mine:
        p = VAULT / k
        if p.exists():
            shutil.copy2(p, p.with_name(p.stem + ".我改过的" + p.suffix))
    for k in add + change:
        dest = VAULT / k
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(new_root / k, dest)
    for k in remove:
        (VAULT / k).unlink(missing_ok=True)
    MANIFEST.write_text(json.dumps({k: sha(p) for k, p in files_under(VAULT).items()}, ensure_ascii=False, indent=0), encoding="utf-8")
    subprocess.run([sys.executable, str(SYS / "工具/链接技能.py")], check=False)
    快照.commit(f"升级到 {ver_new}")
    log(f"【升级】{ver_old} → {ver_new}" + (f"；你改过的 {len(mine)} 个框架文件另存了「.我改过的」副本，看看要不要挪进 我的规则.md" if mine else ""))
    print("升级好了。" + ("你改过的框架文件旧版另存成了「.我改过的」，建议把你的改动挪进 我的规则.md。" if mine else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
