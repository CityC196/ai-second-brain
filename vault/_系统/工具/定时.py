"""把每日整理、周报、审批台装进系统的计划任务（macOS 用 launchd，Linux 用 cron，Windows 用任务计划程序）。

用法：
  定时.py 装        按 _系统/配置.toml 的 [schedule] 装好（重复运行会覆盖旧的）
  定时.py 卸        全部卸掉
  定时.py 看        看装了哪些

电脑在那个时间睡着：macOS 醒来后会补跑；Windows 设了「错过后尽快运行」。
Linux 有 systemd 时用用户定时器（Persistent=true，关机错过的开机补跑），没有才用 cron。
另装一个「开机补跑」：登录时看上次整理是不是前天或更早，是就补一次。
所有任务都用 uv 跑：uv run --python 3.12 <脚本>，不依赖系统自带的 Python。
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from 公共 import SYS, VAULT, config

TAG = "ai-second-brain." + hashlib.md5(str(VAULT).encode()).hexdigest()[:8]
DAYS = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 0, "周一": 1, "周二": 2, "周三": 3, "周四": 4, "周五": 5, "周六": 6, "周日": 0, "周天": 0}


def uv() -> str:
    found = shutil.which("uv") or next((str(p) for p in [Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv"] if p.exists()), None)
    if not found:
        raise SystemExit("没找到 uv。先运行安装脚本，或照 https://docs.astral.sh/uv/ 装好 uv。")
    return found


def jobs() -> list[dict]:
    s = config()["schedule"]
    hh, mm = (int(x) for x in s["daily"].split(":"))
    wd, wt = s["weekly"].split()
    wh, wm = (int(x) for x in wt.split(":"))
    u = uv()
    return [
        {"name": "daily", "label": "每日整理", "cmd": [u, "run", "--python", "3.12", str(SYS / "工具/每日整理.py")], "hour": hh, "minute": mm},
        {"name": "weekly", "label": "周报", "cmd": [u, "run", "--python", "3.12", str(SYS / "工具/周报.py")], "hour": wh, "minute": wm, "weekday": DAYS[wd.lower()]},
        {"name": "catchup", "label": "开机补跑", "cmd": [u, "run", "--python", "3.12", str(SYS / "工具/每日整理.py"), "--补跑"], "login": True, "once": True},
        {"name": "dashboard", "label": "审批台", "cmd": [u, "run", "--python", "3.12", str(SYS / "审批台/server.py")], "login": True},
    ]


# ---------- macOS ----------

def mac_plist(job: dict) -> str:
    args = "".join(f"<string>{a}</string>" for a in job["cmd"])
    logs = SYS / "缓存"
    if job.get("login"):
        when = "<key>RunAtLoad</key><true/>" + ("" if job.get("once") else "<key>KeepAlive</key><true/>")
    else:
        cal = f"<key>Hour</key><integer>{job['hour']}</integer><key>Minute</key><integer>{job['minute']}</integer>"
        if "weekday" in job:
            cal += f"<key>Weekday</key><integer>{job['weekday']}</integer>"
        when = f"<key>StartCalendarInterval</key><dict>{cal}</dict>"
    proxy = "".join(f"<key>{k}</key><string>{os.environ[k]}</string>" for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
                    "https_proxy", "http_proxy", "all_proxy", "no_proxy") if os.environ.get(k))
    path_env = os.pathsep.join([str(Path.home() / ".local/bin"), str(Path.home() / ".local/node/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{TAG}.{job['name']}</string>
<key>ProgramArguments</key><array>{args}</array>
<key>WorkingDirectory</key><string>{VAULT}</string>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>{path_env}</string><key>LANG</key><string>zh_CN.UTF-8</string><key>LC_ALL</key><string>zh_CN.UTF-8</string><key>PYTHONUTF8</key><string>1</string>{proxy}</dict>
{when}
<key>StandardOutPath</key><string>{logs}/{job['name']}.log</string>
<key>StandardErrorPath</key><string>{logs}/{job['name']}.log</string>
</dict></plist>
"""


def mac(action: str) -> None:
    agents = Path.home() / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    uid = os.getuid()
    for job in jobs():
        label = f"{TAG}.{job['name']}"
        plist = agents / f"{label}.plist"
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
        if action == "装":
            (SYS / "缓存").mkdir(parents=True, exist_ok=True)
            plist.write_text(mac_plist(job), encoding="utf-8")
            r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True, text=True)
            print(f"{job['label']}：{'装好了' if r.returncode == 0 else '没装上 ' + r.stderr.strip()}")
        elif action == "卸":
            plist.unlink(missing_ok=True)
            print(f"{job['label']}：卸掉了")
        else:
            r = subprocess.run(["launchctl", "print", f"gui/{uid}/{label}"], capture_output=True)
            print(f"{job['label']}：{'在' if r.returncode == 0 else '没装'}")


# ---------- Linux ----------

def linux(action: str) -> None:
    """有 systemd 用用户定时器（Persistent=true，关机错过的开机补跑）；没有才退回 cron（不补跑）。"""
    if shutil.which("systemctl") and subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0:
        return linux_systemd(action)
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    keep = [ln for ln in cur.splitlines() if TAG not in ln]
    if action == "看":
        print("\n".join(ln for ln in cur.splitlines() if TAG in ln) or "没装")
        return
    if action == "装":
        for job in jobs():
            cmd = " ".join(f"'{c}'" for c in job["cmd"])
            log = SYS / "缓存" / f"{job['name']}.log"
            when = "@reboot" if job.get("login") else f"{job['minute']} {job['hour']} * * {job.get('weekday', '*')}"
            keep.append(f"{when} cd '{VAULT}' && {cmd} >> '{log}' 2>&1 # {TAG}")
    subprocess.run(["crontab", "-"], input="\n".join(keep) + "\n", text=True, check=True)
    print("装好了（cron）" if action == "装" else "卸掉了")


def linux_systemd(action: str) -> None:
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    for job in jobs():
        name = f"{TAG}.{job['name']}"
        svc, tmr = unit_dir / f"{name}.service", unit_dir / f"{name}.timer"
        if action == "看":
            r = subprocess.run(["systemctl", "--user", "is-enabled", f"{name}.{'service' if job.get('login') else 'timer'}"], capture_output=True, text=True)
            print(f"{job['label']}：{'在' if r.returncode == 0 else '没装'}")
            continue
        unit = tmr if not job.get("login") else svc
        subprocess.run(["systemctl", "--user", "disable", "--now", unit.name], capture_output=True)
        if action == "卸":
            svc.unlink(missing_ok=True)
            tmr.unlink(missing_ok=True)
            print(f"{job['label']}：卸掉了")
            continue
        cmd = " ".join(f'"{c}"' for c in job["cmd"])
        kind = "simple" if job.get("login") and not job.get("once") else "oneshot"
        svc.write_text(f"[Unit]\nDescription=AI 第二大脑：{job['label']}\n\n[Service]\nType={kind}\nWorkingDirectory={VAULT}\nExecStart={cmd}\n"
                       + ("Restart=on-failure\n" if kind == "simple" else "")
                       + ("\n[Install]\nWantedBy=default.target\n" if job.get("login") else ""), encoding="utf-8")
        if not job.get("login"):
            on = (f"{days[job['weekday']]} " if "weekday" in job else "") + f"*-*-* {job['hour']:02d}:{job['minute']:02d}:00"
            tmr.write_text(f"[Unit]\nDescription=AI 第二大脑：{job['label']}\n\n[Timer]\nOnCalendar={on}\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        r = subprocess.run(["systemctl", "--user", "enable", "--now", unit.name], capture_output=True, text=True)
        print(f"{job['label']}：{'装好了' if r.returncode == 0 else '没装上 ' + r.stderr.strip()[:200]}")


# ---------- Windows ----------

def windows(action: str) -> None:
    for job in jobs():
        name = f"{TAG}.{job['name']}"
        subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"], capture_output=True)
        if action == "看":
            r = subprocess.run(["schtasks", "/Query", "/TN", name], capture_output=True)
            print(f"{job['label']}：{'在' if r.returncode == 0 else '没装'}")
            continue
        if action != "装":
            print(f"{job['label']}：卸掉了")
            continue
        # 用 PowerShell 建任务，才能设「错过后尽快运行」和「用电池也跑」
        exe, *rest = job["cmd"]
        argline = " ".join(f'"{a}"' for a in rest).replace("'", "''")
        if job.get("login"):
            trig = "New-ScheduledTaskTrigger -AtLogOn"
        elif "weekday" in job:
            day = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][job["weekday"]]
            trig = f"New-ScheduledTaskTrigger -Weekly -DaysOfWeek {day} -At {job['hour']:02d}:{job['minute']:02d}"
        else:
            trig = f"New-ScheduledTaskTrigger -Daily -At {job['hour']:02d}:{job['minute']:02d}"
        ps = (f"$a = New-ScheduledTaskAction -Execute '{exe}' -Argument '{argline}' -WorkingDirectory '{VAULT}'; "
              f"$t = {trig}; $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 6); "
              f"Register-ScheduledTask -TaskName '{name}' -Action $a -Trigger $t -Settings $s -Force | Out-Null")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
        print(f"{job['label']}：{'装好了' if r.returncode == 0 else '没装上 ' + r.stderr.strip()[:200]}")


def main() -> int:
    action = (sys.argv[1] if len(sys.argv) > 1 else "看").replace("install", "装").replace("uninstall", "卸").replace("status", "看")
    if action not in ("装", "卸", "看"):
        print(__doc__)
        return 1
    system = platform.system()
    {"Darwin": mac, "Linux": linux, "Windows": windows}.get(system, lambda a: print(f"不支持 {system}"))(action)
    return 0


if __name__ == "__main__":
    sys.exit(main())
