"""各脚本共用的小工具：找库根目录、读配置、记日志、日期。只用标准库（Python 3.11+）。

库根目录 = 本文件往上两级；设了环境变量 VAULT 时以它为准（测试用）。
"""
from __future__ import annotations

import datetime as _dt
import os
import subprocess
import sys
import tomllib
from pathlib import Path

VAULT = Path(os.environ.get("VAULT") or Path(__file__).resolve().parents[2]).resolve()
SYS = VAULT / "_系统"
TOOLS = SYS / "工具"
CACHE = SYS / "缓存"
LOG = SYS / "日志.md"
CONFIG = SYS / "配置.toml"

# 根目录下的固定文件夹和文件：分拣时不动它们
FIXED_DIRS = ["每周", "阅读", "课程", "项目", "我的思考", "学过的知识", "做法库", "人物", "个人资料", "生活", "录音收件箱", "_系统"]
FIXED_FILES = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "我的规则.md", "README.md"]

DEFAULTS = {
    "user": {"name": ""},
    "agent": {"cli": "claude", "model": "", "light_model": "", "custom_command": [], "timeout_minutes": 60, "extra_args": []},
    "schedule": {"daily": "00:30", "weekly": "Sun 21:00"},
    "recording": {"sources": ["inbox"], "asr": "auto", "keep_audio_days": 0, "language": "zh"},
    "dashboard": {"port": 8765, "lan": False, "assistant_name": "AI"},
    "sort": {"fixed": []},
    "snapshot": {"dir": ""},
    "features": {"read_later": True, "read_later_max": 10, "decisions_due": True, "morning_brief": True, "semantic_index": False},
    "coldstart": {"sources": [], "exclude": [], "redact_ids": True, "max_file_mb": 50, "done": ""},
}

# 后台任务拿不到终端里设的环境变量：密钥、代理写在 ~/.ai-second-brain/env（一行一个 KEY=VALUE），这里读进来，已有的不覆盖
ENV_FILE = Path.home() / ".ai-second-brain" / "env"
if ENV_FILE.exists():
    for _line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        _line = _line.strip().removeprefix("export ").strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

# Windows 控制台默认不是 UTF-8，中文会乱码
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def config() -> dict:
    """默认值加上 _系统/配置.toml 里写了的。读不到配置文件就全用默认值。"""
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    if CONFIG.exists():
        with open(CONFIG, "rb") as f:
            for k, v in tomllib.load(f).items():
                if isinstance(v, dict) and k in cfg:
                    cfg[k].update(v)
                else:
                    cfg[k] = v
    return cfg


def installed() -> bool:
    return CONFIG.exists()


def now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def today() -> _dt.date:
    return _dt.date.today()


def week_dir(day: _dt.date) -> Path:
    """每周/YYYY-MM-DD_MM-DD，周一到周日。"""
    mon = day - _dt.timedelta(days=day.weekday())
    sun = mon + _dt.timedelta(days=6)
    return VAULT / "每周" / f"{mon:%Y-%m-%d}_{sun:%m-%d}"


def log(text: str, failed: bool = False) -> None:
    """在 _系统/日志.md 末尾记一行。failed=True 时带【没跑成】，审批台会把它放到最上面。"""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    tag = "【没跑成】" if failed else ""
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"- {now()} {tag}{text}\n")


def run(cmd: list[str], timeout: float | None = None, cwd: Path | None = None, out: Path | None = None) -> int:
    """跑一条命令（不经过 shell），输出写进 out（没给就丢掉）。返回退出码；超时返回 124，找不到命令返回 127。"""
    fh = open(out, "w", encoding="utf-8") if out else subprocess.DEVNULL
    try:
        p = subprocess.run(cmd, cwd=cwd or VAULT, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                           timeout=timeout, env={**os.environ, "VAULT": str(VAULT), "PYTHONIOENCODING": "utf-8"})
        return p.returncode
    except subprocess.TimeoutExpired:
        return 124
    except FileNotFoundError:
        return 127
    finally:
        if out:
            fh.close()


def py(script: str | Path, *args: str, out: Path | None = None, timeout: float | None = None) -> int:
    """用当前的 Python 跑 _系统/ 下的另一个脚本。"""
    path = Path(script) if Path(script).is_absolute() else SYS / script
    return run([sys.executable, str(path), *args], out=out, timeout=timeout)
