"""无人值守地叫一次 AI 智能体做一件事，不管用户装的是哪个命令行工具。

用法：
  智能体.py <任务名> [键=值 …]      任务说明在 _系统/工具/任务/<任务名>.md，里面的 {键} 换成给的值
  智能体.py --检查                  看配置的命令行工具在不在、能不能跑
  智能体.py --列出                  列出支持的工具和各自的命令

任务说明开头的 frontmatter：
  允许写: 每周/, 课程/, _系统/待审/待审清单.md     （文件夹以 / 结尾；这些之外的改动会被退回）
  档位: 轻 | 重                                     （轻活用配置里的 light_model）
  禁止写: 每周/待办清单.md                          （允许的文件夹里也不许碰的文件，优先于「允许写」）
  可以删: 根目录散落文件                            （分拣要把根目录的文件挪走）
  claude工具: mcp__plaud__get_transcript            （只给 Claude Code 额外放行的工具，可选）

守卫：跑之前给库打快照、记下每个文件的大小和修改时间；跑完对一遍，「允许写」之外被改的文件退回快照里的版本，
新冒出来的挪进 _系统/缓存/越界/，都记进日志【越界】。这样不管哪个工具、权限设得多宽，越界都不会留下。
输出存进 _系统/缓存/任务输出/。最后一行 DONE / NOT_READY / FAILED 由任务自己输出，本脚本照它返回退出码 0 / 3 / 1。
"""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import 快照
from 公共 import CACHE, SYS, VAULT, config, log, now

TASKS = SYS / "工具" / "任务"
SKIP_DIRS = {".obsidian", ".git", ".trash", ".DS_Store", ".workbuddy", ".uv-cache"}  # .workbuddy：WorkBuddy 自己的记忆
# 这些地方随时会有别的东西在写（审批台、手机上传、日志），守卫不管
ALWAYS_OK = ["_系统/缓存/", "_系统/日志.md", "_系统/数据/", "录音收件箱/"]

# 每个工具的无人值守命令。{prompt} 是任务说明，{model} 是模型（没配就整个去掉 model 那两项）。
# 权限都开到「只在这个文件夹里自己做」：工具自己的沙箱管不到的，靠上面的守卫兜底。
CLIS = {
    "claude": {"bin": "claude", "cmd": ["-p", "{prompt}", "--model", "{model}", "--max-turns", "300", "--output-format", "text"]},
    # Codex 无头默认只读、不联网；workspace-write 只能写库里（.agents/ .codex/ 只读），快照由本脚本在库外做
    "codex": {"bin": "codex", "cmd": ["exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-c", "sandbox_workspace_write.network_access=true",
                                      "-C", "{vault}", "-m", "{model}", "{prompt}"]},
    "grok": {"bin": "grok", "cmd": ["-p", "{prompt}", "--always-approve", "--cwd", "{vault}", "-m", "{model}"]},  # Grok Build（原 Cursor）的终端
    "cursor": {"bin": "cursor-agent", "cmd": ["-p", "{prompt}", "--force", "--output-format", "text", "-m", "{model}"]},
    "antigravity": {"bin": "agy", "cmd": ["-p", "{prompt}", "--dangerously-skip-permissions", "-m", "{model}"]},  # 原 Gemini CLI；被拒也返回 0，靠结束标记判断
    "gemini": {"bin": "gemini", "cmd": ["-p", "{prompt}", "--approval-mode", "yolo", "-m", "{model}"]},
    "codebuddy": {"bin": "codebuddy", "cmd": ["-p", "{prompt}", "-y", "--model", "{model}"]},
    "qwen": {"bin": "qwen", "cmd": ["-p", "{prompt}", "--yolo", "-m", "{model}"]},
    "kimi": {"bin": "kimi", "cmd": ["-p", "{prompt}", "-m", "{model}"]},
    "copilot": {"bin": "copilot", "cmd": ["-p", "{prompt}", "--allow-all-tools", "--no-ask-user", "--model", "{model}"]},
    "opencode": {"bin": "opencode", "cmd": ["run", "-m", "{model}", "{prompt}"]},
}


# ---------- 任务说明 ----------

def load_task(name: str, values: dict) -> tuple[dict, str]:
    path = TASKS / f"{name}.md"
    if not path.exists():
        raise SystemExit(f"没有这个任务：{path}")
    text = path.read_text(encoding="utf-8")
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = [x.strip() for x in v.split(",") if x.strip()]
        text = text[m.end():]
    values = {"库": str(VAULT), "现在": now(), **values}
    text = re.sub(r"\{(\w+)\}", lambda mm: str(values.get(mm.group(1), mm.group(0))), text)
    return meta, text.strip()


# ---------- 拼命令 ----------

def find_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for d in [Path.home() / ".local/bin", Path.home() / ".local/node/bin", Path.home() / ".npm-global/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]:
        for ext in ("", ".cmd", ".exe"):
            p = d / f"{name}{ext}"
            if p.exists():
                return str(p)
    return None


def build(cfg: dict, prompt: str, meta: dict) -> list[str]:
    a = cfg["agent"]
    light = (meta.get("档位") or [""])[0] == "轻"
    model = (a.get("light_model") if light else "") or a.get("model") or ""
    if a["cli"] == "custom":
        tpl, binary = list(a.get("custom_command") or []), None
        if not tpl:
            raise SystemExit("agent.cli = custom 时要在 custom_command 里写命令，例如 [\"mycli\", \"-p\", \"{prompt}\"]")
    else:
        spec = CLIS.get(a["cli"])
        if not spec:
            raise SystemExit(f"不认识的工具 {a['cli']}，可选：{', '.join(CLIS)}、custom")
        binary = find_bin(spec["bin"]) or spec["bin"]
        tpl = [binary, *spec["cmd"]]
    out, skip = [], False
    for i, part in enumerate(tpl):
        if skip:
            skip = False
            continue
        if part == "{model}" or (i + 1 < len(tpl) and tpl[i + 1] == "{model}" and part.startswith("-")):
            if not model:
                skip = part != "{model}"
                continue
        out.append(part.replace("{prompt}", prompt).replace("{model}", model).replace("{vault}", str(VAULT)))
    if a["cli"] == "claude":
        out += claude_tools(meta)
    extra = list(a.get("extra_args") or [])
    if tpl and tpl[-1] == "{prompt}":  # 提示词在最后的（codex、opencode），额外参数放它前面
        return out[:-1] + extra + out[-1:]
    return out + extra


def claude_tools(meta: dict) -> list[str]:
    """Claude Code 能精确放行到文件夹，多一层保险。"""
    root = "/" + VAULT.as_posix().lstrip("/")
    tools = ["Read", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite",
             "Bash(uv run:*)", "Bash(python3:*)", "Bash(date:*)", "Bash(ls:*)", "Bash(mkdir:*)", "Bash(mv:*)"]
    for p in meta.get("允许写", []) + ALWAYS_OK:
        pat = f"/{root}/{p}**" if p.endswith("/") else f"/{root}/{p}"
        tools.append(f"Edit({pat})")  # 新版 Claude Code 里 Edit 规则管所有改文件的工具，Write 规则不生效
    tools += meta.get("claude工具", [])
    deny = [f"Edit(/{root}/{p}**)" if p.endswith("/") else f"Edit(/{root}/{p})" for p in meta.get("禁止写", [])]
    return ["--allowedTools", *tools] + (["--disallowedTools", *deny] if deny else [])


# ---------- 守卫 ----------

def manifest() -> dict[str, tuple[int, int]]:
    files = {}
    for dirpath, dirnames, filenames in os.walk(VAULT):
        rel = Path(dirpath).relative_to(VAULT).as_posix()
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not (rel == "_系统" and d == "缓存")]
        for f in filenames:
            if f == ".DS_Store":
                continue
            p = Path(dirpath) / f
            try:
                st = p.stat()
            except OSError:
                continue
            files[p.relative_to(VAULT).as_posix()] = (st.st_size, st.st_mtime_ns)
    return files


def allowed(path: str, rules: list[str], deletable: set[str], is_new: bool = False, deny: list[str] | None = None) -> bool:
    for r in deny or []:
        if (r.endswith("/") and path.startswith(r)) or path == r:
            return False
    if is_new and "/" not in path:  # 根目录新冒出来的文件多半是手机刚传的，下次分拣会处理
        return True
    for r in rules + ALWAYS_OK:
        if (r.endswith("/") and path.startswith(r)) or path == r:
            return True
    top = path.split("/", 1)[0]
    return path in deletable or top in deletable


def guard(before: dict, base: str | None, rules: list[str], deletable: set[str], task: str, deny: list[str] | None = None) -> list[str]:
    after = manifest()
    changed = [p for p in set(before) | set(after) if before.get(p) != after.get(p)]
    bad = sorted(p for p in changed if not allowed(p, rules, deletable, p not in before, deny))
    if not bad:
        return []
    stamp = now().replace(":", "").replace(" ", "_")
    notes = []
    for p in bad:
        if p in after and p not in before:  # 新文件：挪走
            dest = CACHE / "越界" / stamp / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(VAULT / p), dest)
            notes.append(f"{p}（新建的，挪到了 _系统/缓存/越界/{stamp}/）")
        elif base and 快照.g("cat-file", "-e", f"{base}:{p}").returncode == 0:  # 快照里有：退回
            快照.g("checkout", base, "--", p)
            notes.append(f"{p}（{'删了' if p not in after else '改了'}，已从快照退回）")
        else:
            notes.append(f"{p}（{'删了' if p not in after else '改了'}，快照里没有，没法退回）")
    log(f"【越界】任务「{task}」改了不该改的地方：" + "；".join(notes))
    return notes


# ---------- 跑 ----------

def run_task(name: str, values: dict | None = None, deletable: set[str] | None = None) -> tuple[int, str]:
    """跑一个任务，返回 (退出码, 最后一行标记)。0=DONE，3=NOT_READY，1=失败。"""
    cfg = config()
    meta, prompt = load_task(name, values or {})
    cmd = build(cfg, prompt, meta)
    base = 快照.commit(f"任务前：{name}")
    before = manifest()
    out_dir = CACHE / "任务输出"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")  # 带秒：一分钟里跑好几批也不互相覆盖
    out = out_dir / f"{stamp}-{name}.txt"
    timeout = float(cfg["agent"].get("timeout_minutes") or 60) * 60
    # uv 的缓存放进库里：Codex 这类沙箱只许写工作区，放默认位置会被挡
    env = {**os.environ, "VAULT": str(VAULT), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR") or str(VAULT / ".uv-cache")}
    try:
        with open(out, "w", encoding="utf-8") as fh:
            p = subprocess.run(cmd, cwd=VAULT, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout, env=env)
        code = p.returncode
    except FileNotFoundError:
        out.write_text(f"找不到命令 {cmd[0]}。先装好它，或在 _系统/配置.toml 的 [agent] cli 里换一个。", encoding="utf-8")
        code = 127
    except subprocess.TimeoutExpired:
        code = 124
    guard(before, base, meta.get("允许写", []), (deletable or set()) | set(meta.get("可以删", [])) - {"根目录散落文件"}, name, meta.get("禁止写", []))
    text = out.read_text(encoding="utf-8", errors="replace")
    marks = [ln.strip() for ln in text.splitlines() if re.match(r"^\s*(DONE|NOT_READY|FAILED)", ln)]
    last = marks[-1] if marks else ""
    if last.startswith("DONE"):
        return 0, last
    if last.startswith("NOT_READY"):
        return 3, last
    reason = last or {127: "找不到命令行工具", 124: "超时"}.get(code) or diagnose(text) or f"没有结束标记（退出码 {code}）"
    return 1, f"FAILED: {reason}（输出见 {out.relative_to(VAULT).as_posix()}）"


def diagnose(text: str) -> str:
    """常见故障翻译成一句人话（只看输出最后一段，任务说明本身不算）。"""
    t = text[-3000:].lower()
    rules = [
        (("failed to authenticate", "oauth session expired", "invalid auth", "not logged in", "please login", "401 unauthorized", "invalid api key"),
         "登录过期或密钥不对：在终端里打开一次这个工具重新登录（Claude Code 可以用 claude setup-token 拿长期凭证，写进 ~/.ai-second-brain/env）"),
        (("model is not supported", "model not found", "unknown model", "invalid model", "does not exist or you do not have access"),
         "模型用不了：在 _系统/配置.toml 的 [agent] model 里换一个这个账号能用的模型，或者留空用默认的"),
        (("usage limit", "rate limit", "quota", "credit balance", "429 too many"), "额度用完了，等额度恢复后会自动补跑"),
        (("enotfound", "econnreset", "econnrefused", "could not resolve host", "network error", "connection refused", "connect timeout"),
         "连不上网（要开代理的话，确认代理在后台开着，见 ~/.ai-second-brain/env）"),
    ]
    for keys, msg in rules:
        if any(k in t for k in keys):
            return msg
    return ""


def check() -> int:
    cfg = config()
    a = cfg["agent"]
    if a["cli"] == "custom":
        print("用的是自定义命令：", a.get("custom_command"))
        return 0
    spec = CLIS.get(a["cli"])
    if not spec:
        print(f"不认识的工具 {a['cli']}")
        return 1
    b = find_bin(spec["bin"])
    if not b:
        print(f"没找到 {spec['bin']}。先装好它，或在 _系统/配置.toml 的 [agent] cli 里换一个。")
        return 1
    print(f"用 {a['cli']}：{b}")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[0] in ("--检查", "--check"):
        return check()
    if args[0] in ("--列出", "--list"):
        for k, v in CLIS.items():
            print(f"{k:10} {v['bin']} {' '.join(v['cmd'])}")
        return 0
    values = dict(a.split("=", 1) for a in args[1:] if "=" in a)
    code, mark = run_task(args[0], values)
    print(mark)
    return code


if __name__ == "__main__":
    sys.exit(main())
