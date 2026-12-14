# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "requests>=2.31",
#   "imageio-ffmpeg>=0.5",
# ]
# ///
"""阿里云百炼录音文件识别引擎：paraformer-v2，带说话人分离。按时长计费（约 0.29 元/小时，北京地域每月送 10 小时）。

由 转写.py 调用：uv run --python 3.12 dashscope_引擎.py <16k 单声道 wav> <输出 json>
  --安装   装依赖、用密钥请求一次上传凭证，确认密钥能用（不花钱）
  --自检   同上，几秒内出结论
流程（照百炼文档）：wav 压成 m4a → 申请临时存储的上传凭证 → 传到 OSS 拿 oss:// 链接（48 小时后自动删）
  → 提交异步识别任务（请求头带 X-DashScope-OssResourceResolve: enable）→ 轮询任务 → 下载识别结果 json。
环境变量：DASHSCOPE_API_KEY（必填，北京地域的 key；写在 ~/.ai-second-brain/env 里后台任务也能读到）、
  ASR_LANGUAGE、ASR_SPK（1 分说话人）、DASHSCOPE_ASR_MODEL（默认 paraformer-v2，也可 fun-asr）、DASHSCOPE_BASE_URL
退出码：0 成功；10 这个文件有问题；11 环境有问题（没密钥、密钥不对、断网）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

BASE = os.environ.get("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com").rstrip("/")
MODEL = os.environ.get("DASHSCOPE_ASR_MODEL", "paraformer-v2")
KEY_HINT = "在 ~/.ai-second-brain/env 里加一行 DASHSCOPE_API_KEY=sk-...（百炼控制台 → API-KEY，选北京地域）"


class EnvProblem(Exception):
    pass


class FileProblem(Exception):
    pass


# ---------- 纯函数（测试直接调） ----------

def language_hints(lang: str) -> list[str] | None:
    lang = (lang or "zh").lower()
    if lang == "auto":
        return None
    return ["zh", "en"] if lang == "zh" else [lang]


def submit_body(oss_url: str, lang: str, spk: bool, model: str = MODEL) -> dict:
    params: dict = {"diarization_enabled": bool(spk)}
    hints = language_hints(lang)
    if hints:
        params["language_hints"] = hints
    return {"model": model, "input": {"file_urls": [oss_url]}, "parameters": params}


def segments_from_result(result: dict) -> list[dict]:
    """识别结果 json → 统一的片段。时间是毫秒；speaker_id 只在开了说话人分离时有。"""
    segs = []
    for tr in result.get("transcripts") or []:
        for s in tr.get("sentences") or []:
            text = (s.get("text") or "").strip()
            if not text:
                continue
            segs.append({"start": round(s.get("begin_time", 0) / 1000.0, 2), "end": round(s.get("end_time", 0) / 1000.0, 2),
                         "speaker": s.get("speaker_id"), "text": text})
    return sorted(segs, key=lambda x: x["start"])


# ---------- 网络 ----------

def api_key() -> str:
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        raise EnvProblem(f"没设 DASHSCOPE_API_KEY：{KEY_HINT}")
    return key


def call(method: str, url: str, **kw):
    import requests
    try:
        r = requests.request(method, url, timeout=kw.pop("timeout", 60), **kw)
    except requests.RequestException as e:
        raise EnvProblem(f"连不上百炼：{e}") from e
    if r.status_code in (401, 403):
        raise EnvProblem(f"密钥不对或没开通（HTTP {r.status_code}）：{r.text[:200]}；{KEY_HINT}")
    return r


def get_policy(key: str) -> dict:
    r = call("GET", f"{BASE}/api/v1/uploads", params={"action": "getPolicy", "model": MODEL},
             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, timeout=15)
    if r.status_code != 200:
        raise EnvProblem(f"拿不到上传凭证（HTTP {r.status_code}）：{r.text[:200]}")
    return r.json()["data"]


def upload(key: str, path: Path) -> str:
    """传到百炼的临时存储，返回 oss:// 链接（48 小时有效）。"""
    pol = get_policy(key)
    size_mb = path.stat().st_size / 1024 / 1024
    if pol.get("max_file_size_mb") and size_mb > float(pol["max_file_size_mb"]):
        raise FileProblem(f"文件 {size_mb:.0f} MB，超过临时存储单文件上限 {pol['max_file_size_mb']} MB")
    obj = f"{pol['upload_dir']}/{uuid.uuid4().hex}{path.suffix}"
    fields = {  # file 必须是最后一个表单域；requests 会把 data 放在 files 前面
        "OSSAccessKeyId": pol["oss_access_key_id"], "Signature": pol["signature"], "policy": pol["policy"],
        "x-oss-object-acl": pol["x_oss_object_acl"], "x-oss-forbid-overwrite": pol["x_oss_forbid_overwrite"],
        "key": obj, "success_action_status": "200",
    }
    with open(path, "rb") as fh:
        r = call("POST", pol["upload_host"], data=fields, files={"file": (path.name, fh)}, timeout=600)
    if r.status_code != 200:
        raise EnvProblem(f"上传到临时存储失败（HTTP {r.status_code}）：{r.text[:200]}")
    return f"oss://{obj}"


def submit(key: str, oss_url: str, lang: str, spk: bool) -> str:
    r = call("POST", f"{BASE}/api/v1/services/audio/asr/transcription", json=submit_body(oss_url, lang, spk),
             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                      "X-DashScope-Async": "enable", "X-DashScope-OssResourceResolve": "enable"})
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or not data.get("output", {}).get("task_id"):
        raise FileProblem(f"提交识别任务失败（HTTP {r.status_code}）：{data.get('code', '')} {data.get('message', r.text[:200])}")
    return data["output"]["task_id"]


def wait(key: str, task_id: str) -> dict:
    """轮询到任务结束，返回识别结果 json。没识别出语音返回空结果。"""
    delay = 2.0
    while True:
        r = call("GET", f"{BASE}/api/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {key}"})
        if r.status_code == 405:  # 文档里也写过用 POST 查
            r = call("POST", f"{BASE}/api/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {key}"})
        out = (r.json() if r.status_code == 200 else {}).get("output") or {}
        status = out.get("task_status")
        if status in ("PENDING", "RUNNING"):
            time.sleep(delay)
            delay = min(delay * 1.5, 15)
            continue
        results = out.get("results") or []
        res = results[0] if results else {}
        if status == "SUCCEEDED" and res.get("subtask_status", "SUCCEEDED") == "SUCCEEDED" and res.get("transcription_url"):
            got = call("GET", res["transcription_url"], timeout=120)
            if got.status_code != 200:
                raise FileProblem(f"下载识别结果失败（HTTP {got.status_code}）")
            return got.json()
        code = res.get("code") or out.get("code") or status or f"HTTP {r.status_code}"
        if code == "SUCCESS_WITH_NO_VALID_FRAGMENT":
            return {"transcripts": []}
        raise FileProblem(f"识别失败：{code} {res.get('message') or out.get('message') or ''}".strip())


def compress(wav: Path, folder: Path) -> Path:
    """wav 太大：压成 48 kbps 的 m4a 再传（1 小时约 20 MB）。"""
    import imageio_ffmpeg
    dst = folder / "audio.m4a"
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-i", str(wav), "-c:a", "aac",
                        "-b:a", "48k", str(dst)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not dst.exists():
        raise FileProblem(f"压缩音频失败：{(r.stderr or '').strip().splitlines()[-1:]}")
    return dst


def transcribe(wav: Path, lang: str, spk: bool) -> dict:
    key = api_key()
    with tempfile.TemporaryDirectory() as td:
        audio = compress(wav, Path(td))
        print(f"上传 {audio.stat().st_size / 1024 / 1024:.1f} MB 到百炼临时存储……", flush=True)
        task = submit(key, upload(key, audio), lang, spk)
    print(f"已提交识别任务 {task}，等结果……", flush=True)
    result = wait(key, task)
    dur = (result.get("properties") or {}).get("original_duration_in_milliseconds")
    return {"engine": {"name": "dashscope", "asr_model": MODEL, "spk_model": MODEL if spk else None, "task_id": task},
            "language": lang, "duration_sec": round(dur / 1000.0, 2) if dur else None, "diarized": bool(spk),
            "segments": segments_from_result(result)}


def check() -> None:
    get_policy(api_key())
    print(f"阿里云百炼 {MODEL}，密钥能用")


def main(argv: list[str]) -> int:
    try:
        if argv[:1] in (["--安装"], ["--自检"]):
            check()
            return 0
        if len(argv) != 2:
            print(__doc__)
            return 2
        data = transcribe(Path(argv[0]), os.environ.get("ASR_LANGUAGE", "zh"), os.environ.get("ASR_SPK", "1") == "1")
        Path(argv[1]).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    except EnvProblem as e:
        print(f"错误：{e}", file=sys.stderr)
        return 11
    except FileProblem as e:
        print(f"错误：{e}", file=sys.stderr)
        return 10
    except ImportError as e:
        print(f"错误：依赖没装好：{e}", file=sys.stderr)
        return 11
    except Exception as e:
        print(f"错误：{type(e).__name__}: {e}", file=sys.stderr)
        return 10


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
