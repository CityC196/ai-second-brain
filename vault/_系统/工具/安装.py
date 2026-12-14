"""安装、自检、卸载。由安装向导（_系统/技能/setup）带着用户跑，也可以自己在终端跑。

用法：
  安装.py 检查                       看这台电脑的情况：系统、uv、git、ffmpeg、装了哪些 AI 命令行工具、网络、显卡、是不是在同步盘里
  安装.py 应用 [选项…]               写配置、配镜像、链接技能、装定时任务、打第一次快照
      --称呼 小王  --智能体 claude  --每日 00:30  --周报 "Sun 21:00"  --转写 auto
      --国内镜像 自动|是|否（默认自动）  --定时 是|否  --手机访问 是|否
  安装.py 自检                       逐项看能不能用：配置、智能体、审批台、转写、定时、快照
  安装.py 卸载                       撤掉定时任务和技能链接；笔记一律不动

每一步只做说了的事；已有的文件不覆盖（配置除外：应用时按给的选项改）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

from 公共 import CONFIG, SYS, VAULT, config, log, now

AGENTS = {"claude": "claude", "codex": "codex", "grok": "grok", "cursor": "cursor-agent", "antigravity": "agy", "gemini": "gemini",
          "qwen": "qwen", "kimi": "kimi", "codebuddy": "codebuddy", "copilot": "copilot", "opencode": "opencode"}
SITES = {"GitHub": "https://github.com", "清华 PyPI 镜像": "https://pypi.tuna.tsinghua.edu.cn/simple/",
         "HuggingFace": "https://huggingface.co", "ModelScope": "https://www.modelscope.cn",
         "Anthropic": "https://api.anthropic.com", "OpenAI": "https://api.openai.com", "DeepSeek": "https://api.deepseek.com"}
UV_TOML = """# 国内网络用的镜像（安装时选了「国内镜像」才有这个文件）。删掉它就回到官方源。
python-install-mirror = "https://mirrors.ustc.edu.cn/github-release/astral-sh/python-build-standalone/"

[[index]]
url = "https://pypi.tuna.tsinghua.edu.cn/simple"
default = true
"""


def which(name: str) -> str | None:
    from 智能体 import find_bin
    return find_bin(name)


def reachable(url: str) -> bool:
    try:
        urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=5)
        return True
    except urllib.error.HTTPError:
        return True  # 连上了，只是这个地址不让 HEAD
    except (OSError, ValueError):
        return False


def gpu() -> str:
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return "apple"
    if shutil.which("nvidia-smi"):
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return "nvidia：" + r.stdout.strip().splitlines()[0]
    return "无"


def in_sync_folder() -> str:
    p = str(VAULT)
    for key, name in [("Mobile Documents", "iCloud"), ("OneDrive", "OneDrive"), ("Dropbox", "Dropbox"), ("Nutstore", "坚果云"),
                      ("坚果云", "坚果云"), ("Google Drive", "Google Drive"), ("BaiduNetdisk", "百度网盘")]:
        if key in p:
            return name
    return ""


def check() -> dict:
    info = {
        "系统": f"{platform.system()} {platform.release()} {platform.machine()}",
        "库": str(VAULT),
        "已安装": CONFIG.exists(),
        "Python": sys.version.split()[0],
        "uv": shutil.which("uv") or "",
        "git": shutil.which("git") or "",
        "ffmpeg": shutil.which("ffmpeg") or "",
        "显卡": gpu(),
        "同步盘": in_sync_folder(),
        "AI 命令行工具": {k: v for k, v in ((k, which(b)) for k, b in AGENTS.items()) if v},
        "网络": {name: reachable(url) for name, url in SITES.items()},
        "剩余空间GB": round(shutil.disk_usage(VAULT).free / 1e9, 1),
    }
    return info


def show_check() -> int:
    i = check()
    print(json.dumps(i, ensure_ascii=False, indent=1))
    tips = []
    if not i["uv"]:
        tips.append("没装 uv：安装脚本会装；或者照 https://docs.astral.sh/uv/ 装")
    if not i["git"]:
        tips.append("没装 git：快照（改错了能找回）用不了，建议装上")
    if not i["AI 命令行工具"]:
        tips.append("没找到任何 AI 命令行工具：自动整理要用一个（Claude Code、Codex、Gemini CLI、Qwen Code、Kimi Code 之一）")
    if i["同步盘"]:
        tips.append(f"库在 {i['同步盘']} 里：后台任务可能被同步卡住或弹授权，建议挪到同步盘外面，手机端用上传页")
    if not i["网络"].get("GitHub") and i["网络"].get("清华 PyPI 镜像"):
        tips.append("GitHub 连不上、国内镜像能连：建议选「国内镜像」")
    for t in tips:
        print("提醒：" + t)
    return 0


def set_value(text: str, section: str, key: str, val: str) -> str:
    """改 TOML 里某一节的某一项，保留行尾注释；没有这一项就加在这一节末尾，没有这一节就加在文件末尾。"""
    lines = text.splitlines()
    cur, last_in_section = None, None
    for i, line in enumerate(lines):
        m = re.match(r"^\[([\w.-]+)\]", line)
        if m:
            cur = m.group(1)
            continue
        if cur == section:
            last_in_section = i
            if re.match(rf"^{key}\s*=", line):
                note = re.search(r"\s{2,}#.*$", line)
                lines[i] = f"{key} = {val}" + (note.group(0) if note else "")
                return "\n".join(lines) + "\n"
    if last_in_section is not None:
        lines.insert(last_in_section + 1, f"{key} = {val}")
    else:
        lines += ["", f"[{section}]", f"{key} = {val}"]
    return "\n".join(lines) + "\n"


def set_config(opts: dict) -> None:
    """改 _系统/配置.toml 里的几项；文件不在就从模板建。保留注释和其他项。"""
    tpl = SYS / "配置.模板.toml"
    text = CONFIG.read_text(encoding="utf-8") if CONFIG.exists() else tpl.read_text(encoding="utf-8")
    keys = {"称呼": ("user", "name"), "智能体": ("agent", "cli"), "每日": ("schedule", "daily"), "周报": ("schedule", "weekly"),
            "转写": ("recording", "asr"), "手机访问": ("dashboard", "lan")}
    for opt, (section, key) in keys.items():
        if opt in opts:
            v = opts[opt]
            val = ("true" if v in ("是", "true", "yes") else "false") if key == "lan" else json.dumps(v, ensure_ascii=False)
            text = set_value(text, section, key, val)
    CONFIG.write_text(text, encoding="utf-8")


def want_mirror(opt: str) -> bool:
    """--国内镜像 的值：是 / 否 / 自动（GitHub 或 HuggingFace 连不上就用，多半在国内网络里）。"""
    if opt == "自动":
        return not (reachable(SITES["GitHub"]) and reachable(SITES["HuggingFace"]))
    return opt == "是"


def apply(argv: list[str]) -> int:
    opts = {}
    for i, a in enumerate(argv):
        if a.startswith("--") and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1]
    print(f"== {now()} 应用安装选项：{opts}")
    first = not CONFIG.exists()
    set_config(opts)
    if first:  # 装进一个已有的库：原来根目录下的东西都算固定的，分拣不动它们
        from 公共 import FIXED_DIRS, FIXED_FILES
        mine = sorted(p.name for p in VAULT.iterdir() if not p.name.startswith(".") and p.name not in FIXED_DIRS + FIXED_FILES + ["uv.toml"])
        if mine:
            text = CONFIG.read_text(encoding="utf-8")
            text = re.sub(r"^fixed = \[\]", "fixed = " + json.dumps(mine, ensure_ascii=False), text, count=1, flags=re.M)
            CONFIG.write_text(text, encoding="utf-8")
            print(f"已有的 {len(mine)} 个顶层文件和文件夹记成固定的，分拣不会动它们")
    print("配置：写好了 _系统/配置.toml")
    mirror = want_mirror(opts.get("国内镜像", "自动"))
    if opts.get("国内镜像", "自动") == "自动":
        print(f"镜像：自动判断为「{'是' if mirror else '否'}」")
    if mirror:
        p = VAULT / "uv.toml"
        if not p.exists():
            p.write_text(UV_TOML, encoding="utf-8")
        print("镜像：写好了 uv.toml（清华 PyPI、中科大 Python）")
    for d in ["每周", "阅读", "课程", "项目", "我的思考", "学过的知识", "做法库", "人物", "个人资料", "生活", "录音收件箱",
              "_系统/录音/文字稿", "_系统/录音/音频", "_系统/数据", "_系统/缓存", "_系统/待审/打算删的"]:
        (VAULT / d).mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, str(SYS / "工具/链接技能.py")], check=False)
    import 快照
    print("快照：" + ("打好了第一次" if 快照.commit("安装") else "git 用不了，跳过"))
    from 升级 import MANIFEST, files_under, sha
    MANIFEST.write_text(json.dumps({k: sha(p) for k, p in files_under(VAULT).items()}, ensure_ascii=False, indent=0), encoding="utf-8")
    if opts.get("定时", "是") == "是":
        subprocess.run([sys.executable, str(SYS / "工具/定时.py"), "装"], check=False)
    log(f"【安装】{opts}")
    return 0


def doctor() -> int:
    cfg = config()
    rows = []

    def row(name, ok, note=""):
        rows.append((name, ok, note))

    row("配置", CONFIG.exists(), "" if CONFIG.exists() else "还没装：跑 安装.py 应用")
    from 智能体 import CLIS, find_bin
    cli = cfg["agent"]["cli"]
    b = find_bin(CLIS[cli]["bin"]) if cli in CLIS else None
    row(f"智能体（{cli}）", bool(b) or cli == "custom", b or "没找到这个命令行工具")
    port = cfg["dashboard"]["port"]
    with socket.socket() as s:
        s.settimeout(1)
        up = s.connect_ex(("127.0.0.1", int(port))) == 0
    row("审批台", up, f"http://127.0.0.1:{port}" if up else "没在跑：uv run _系统/审批台/server.py --open")
    asr = cfg["recording"]["asr"]
    if asr == "none":
        row("录音转写", True, "没开")
    else:
        r = subprocess.run(["uv", "run", str(SYS / "录音/转写.py"), "--自检"], capture_output=True, text=True, cwd=VAULT, timeout=600) if shutil.which("uv") else None
        row(f"录音转写（{asr}）", bool(r and r.returncode == 0), (r.stdout or r.stderr).strip().splitlines()[-1] if r and (r.stdout or r.stderr).strip() else "跑不了自检")
    r = subprocess.run([sys.executable, str(SYS / "工具/定时.py"), "看"], capture_output=True, text=True)
    row("定时任务", "没装" not in r.stdout and r.returncode == 0, r.stdout.strip().replace("\n", "；"))
    import 快照
    row("快照", bool(shutil.which("git")), str(快照.git_dir()) if shutil.which("git") else "没装 git")
    for name, ok, note in rows:
        print(f"{'✓' if ok else '✗'} {name}  {note}")
    done = cfg.get("coldstart", {}).get("done", "")
    print(f"· 冷启动  {'做完了（' + done + '）' if done and done != '跳过' else '没做（说「冷启动」开始）' if not done else '先不做'}")
    return 0 if all(ok for _, ok, _ in rows) else 1


def uninstall() -> int:
    subprocess.run([sys.executable, str(SYS / "工具/定时.py"), "卸"], check=False)
    subprocess.run([sys.executable, str(SYS / "工具/链接技能.py"), "--卸"], check=False)
    log("【卸载】撤掉了定时任务和技能链接；笔记没动")
    print("撤掉了定时任务和技能链接。笔记都还在，删不删这个文件夹由你决定。")
    return 0


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd in ("检查", "check"):
        return show_check()
    if cmd in ("应用", "apply"):
        return apply(sys.argv[2:])
    if cmd in ("自检", "doctor"):
        return doctor()
    if cmd in ("卸载", "uninstall"):
        return uninstall()
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
