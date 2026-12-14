# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "numpy",
#   "soundfile",
#   "modelscope",
#   "mlx-qwen3-asr>=0.4; sys_platform == 'darwin' and platform_machine == 'arm64'",
# ]
# ///
"""两步法高精度档（可选，[recording] asr = "funasr-qwen"）：
第一步 funasr_引擎.py 的 Paraformer 流水线定「谁、什么时候说」；第二步 Qwen3-ASR-1.7B 按每人每段发言（最长约 60 秒）重转文字。
中英混说、英文术语明显更准；比只跑第一步慢一倍左右，多下约 2 GB 模型。
- Apple 芯片 Mac：第二步用 mlx-qwen3-asr（不装 PyTorch），模型 mlx-community/Qwen3-ASR-1.7B-8bit 从 ModelScope 下（约 2 GB）
- 有 NVIDIA 显卡：第二步另起一个 uv 环境用官方 qwen-asr，模型 Qwen/Qwen3-ASR-1.7B 从 ModelScope 下（约 4.7 GB）
- 别的电脑（纯 CPU）：只跑第一步，结果和 funasr 引擎一样
第二步出问题时退回第一步的结果，不让整段录音白跑；文字稿「来源」里会写明。

由 转写.py 调用：uv run --python 3.12 funasr-qwen_引擎.py <16k 单声道 wav> <输出 json>；--安装、--自检 同别的引擎。
环境变量同 funasr_引擎.py（ASR_LANGUAGE、ASR_SPK、ASR_HOTWORDS 也当 Qwen3-ASR 的提示词）；QWEN_ASR_MODEL 可换模型。
退出码：0 成功；10 这个文件有问题；11 环境有问题
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STEP1 = HERE / "funasr_引擎.py"
MLX_MODEL = os.environ.get("QWEN_ASR_MODEL") or "mlx-community/Qwen3-ASR-1.7B-8bit"
CUDA_MODEL = os.environ.get("QWEN_ASR_MODEL") or "Qwen/Qwen3-ASR-1.7B"
LANG_NAMES = {"zh": "Chinese", "en": "English", "yue": "Cantonese", "ja": "Japanese", "ko": "Korean"}
TURN_MAX = 60.0   # 一次送给 Qwen3-ASR 的最长一段
PAD = 0.15        # 每段前后多切一点，免得切掉字；不超过和邻段空隙的一半
SR = 16000


class EnvProblem(Exception):
    pass


class FileProblem(Exception):
    pass


# ---------- 纯函数（测试直接调） ----------

def make_turns(segs: list[dict], total: float, max_sec: float = TURN_MAX, pad: float = PAD) -> list[dict]:
    """把同一人连续的句子合成一段发言（不超过 max_sec），再算出切音频的起止（前后各留一点）。"""
    turns: list[dict] = []
    for s in sorted(segs, key=lambda x: x["start"]):
        last = turns[-1] if turns else None
        if last and last["speaker"] == s.get("speaker") and s["end"] - last["start"] <= max_sec:
            last["end"] = s["end"]
            last["text"] += s["text"]
        else:
            turns.append({"start": s["start"], "end": s["end"], "speaker": s.get("speaker"), "text": s["text"]})
    for i, t in enumerate(turns):
        before = t["start"] - turns[i - 1]["end"] if i else pad * 2
        after = turns[i + 1]["start"] - t["end"] if i + 1 < len(turns) else pad * 2
        t["cut"] = (max(0.0, t["start"] - min(pad, max(before, 0) / 2)), min(total, t["end"] + min(pad, max(after, 0) / 2)))
    return turns


def step2_backend() -> str:
    """mlx（Apple 芯片）/ cuda（有 NVIDIA）/ none（只跑第一步）。"""
    if os.environ.get("QWEN_BACKEND"):
        return os.environ["QWEN_BACKEND"]
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return "mlx"
    if shutil.which("nvidia-smi"):
        return "cuda"
    return "none"


# ---------- 第一步 ----------

def uv_cmd(script: Path, *args: str, offline: bool = False) -> list[str]:
    if os.environ.get("ASR_RUN_DIRECT"):
        return [sys.executable, str(script), *args]
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise EnvProblem("找不到 uv")
    cmd = [uv, "run", "--python", "3.12", *(["--offline"] if offline else [])]
    if os.name == "nt" and shutil.which("nvidia-smi"):
        cmd += ["--index", "https://download.pytorch.org/whl/cu126", "--index-strategy", "unsafe-best-match"]
    return cmd + [str(script), *args]


def run_step1(*args: str, offline: bool = False) -> None:
    env = {**os.environ, "ASR_FUNASR_MODEL": "paraformer"}
    r = subprocess.run(uv_cmd(STEP1, *args, offline=offline), env=env, stdin=subprocess.DEVNULL)
    if r.returncode == 10:
        raise FileProblem("第一步（funasr）没转成，原因见上面")
    if r.returncode != 0:
        raise EnvProblem(f"第一步（funasr）用不了（退出码 {r.returncode}），原因见上面")


# ---------- 第二步 ----------

def qwen_dir(mid: str, download: bool = True) -> str:
    from modelscope import snapshot_download
    try:
        return snapshot_download(mid, local_files_only=True)
    except Exception:
        if not download:
            raise EnvProblem(f"Qwen3-ASR 模型 {mid} 还没下")
    try:
        return snapshot_download(mid)
    except Exception as e:
        raise EnvProblem(f"Qwen3-ASR 模型 {mid} 下不下来：{e}") from e


def rewrite_mlx(wav: Path, turns: list[dict], lang: str, context: str) -> list[str]:
    import soundfile as sf
    try:
        from mlx_qwen3_asr import Session
    except ImportError as e:
        raise EnvProblem(f"mlx-qwen3-asr 没装好：{e}") from e
    audio, _ = sf.read(str(wav), dtype="float32")
    try:
        sess = Session(model=qwen_dir(MLX_MODEL))
    except EnvProblem:
        raise
    except Exception as e:
        raise EnvProblem(f"加载 Qwen3-ASR 失败：{e}") from e
    out = []
    for t in turns:
        a, b = (int(x * SR) for x in t["cut"])
        if b - a < int(0.3 * SR):
            out.append("")
            continue
        r = sess.transcribe(audio[a:b], language=LANG_NAMES.get(lang), context=context)
        out.append((r.text or "").strip())
    return out


def rewrite_cuda_main(wav: str, turns_json: str, out_json: str) -> int:
    """在装了 qwen-asr 的另一个环境里跑：读段落，写回每段的文字。"""
    import soundfile as sf
    import torch
    from qwen_asr import Qwen3ASRModel
    job = json.loads(Path(turns_json).read_text(encoding="utf-8"))
    audio, _ = sf.read(wav, dtype="float32")
    model = Qwen3ASRModel.from_pretrained(qwen_dir(CUDA_MODEL), dtype=torch.bfloat16, device_map="cuda:0",
                                          max_inference_batch_size=8, max_new_tokens=512)
    clips = [(audio[int(a * SR):int(b * SR)], SR) for a, b in job["cuts"]]
    kw = {"language": LANG_NAMES.get(job["lang"])}
    if job.get("context"):
        kw["context"] = job["context"]
    try:
        res = model.transcribe(audio=clips, **kw)
    except TypeError:  # 老版本不认 context
        kw.pop("context", None)
        res = model.transcribe(audio=clips, **kw)
    Path(out_json).write_text(json.dumps([(x.text or "").strip() for x in res], ensure_ascii=False), encoding="utf-8")
    return 0


def cuda_cmd(*args: str, offline: bool = False) -> list[str]:
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise EnvProblem("找不到 uv")
    cmd = [uv, "run", "--no-project", "--python", "3.12", *(["--offline"] if offline else []),
           "--with", "qwen-asr", "--with", "torch", "--with", "modelscope", "--with", "soundfile"]
    if os.name == "nt":  # Windows 上 PyPI 的 PyTorch 只有 CPU 版
        cmd += ["--index", "https://download.pytorch.org/whl/cu126", "--index-strategy", "unsafe-best-match"]
    return cmd + ["python", str(Path(__file__).resolve()), *args]


def rewrite_cuda(wav: Path, turns: list[dict], lang: str, context: str, td: Path) -> list[str]:
    job, out = td / "turns.json", td / "texts.json"
    job.write_text(json.dumps({"cuts": [t["cut"] for t in turns], "lang": lang, "context": context}, ensure_ascii=False),
                   encoding="utf-8")
    r = subprocess.run(cuda_cmd("--cuda-step2", str(wav), str(job), str(out)), stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not out.exists():
        raise EnvProblem(f"qwen-asr（CUDA）没跑成（退出码 {r.returncode}）")
    return json.loads(out.read_text(encoding="utf-8"))


def transcribe(wav: Path, out: Path, lang: str) -> dict:
    with tempfile.TemporaryDirectory() as td:
        step1 = Path(td) / "step1.json"
        run_step1(str(wav), str(step1))
        data = json.loads(step1.read_text(encoding="utf-8"))
        backend = step2_backend()
        segs = data.get("segments") or []
        if backend == "none" or not segs:
            data["engine"]["label"] = "本地转写（funasr；这台电脑没有 Apple 芯片或 NVIDIA 显卡，只跑了第一步）"
            return data
        turns = make_turns(segs, float(data.get("duration_sec") or segs[-1]["end"]))
        hot = os.environ.get("ASR_HOTWORDS", "").strip()
        context = f"可能出现的词：{hot}" if hot else ""
        print(f"第二步：Qwen3-ASR（{backend}）重转 {len(turns)} 段发言……", flush=True)
        try:
            texts = rewrite_mlx(wav, turns, lang, context) if backend == "mlx" else rewrite_cuda(wav, turns, lang, context, Path(td))
        except Exception as e:  # 第二步出什么问题都退回第一步的结果
            print(f"第二步没跑成，先用第一步的结果：{e}", file=sys.stderr, flush=True)
            data["engine"]["label"] = "本地转写（funasr；Qwen3-ASR 那一步没跑成，只有第一步的结果）"
            return data
    data["segments"] = [{"start": t["start"], "end": t["end"], "speaker": t["speaker"], "text": txt or t["text"]}
                        for t, txt in zip(turns, texts)]
    data["engine"].update({"name": "funasr-qwen", "asr_model": MLX_MODEL if backend == "mlx" else CUDA_MODEL,
                           "step2": backend, "label": "本地转写（funasr 分说话人 + Qwen3-ASR 重转文字）"})
    return data


def install() -> None:
    print("第一步的模型（funasr Paraformer 流水线）：", flush=True)
    run_step1("--安装")
    backend = step2_backend()
    if backend == "none":
        print("这台电脑没有 Apple 芯片或 NVIDIA 显卡：Qwen3-ASR 那一步跑不动，只装第一步，效果和 funasr 引擎一样", flush=True)
        return
    if backend == "mlx":
        print(f"第二步的模型 {MLX_MODEL}（约 2 GB，从 ModelScope 下）……", flush=True)
        qwen_dir(MLX_MODEL)
        from mlx_qwen3_asr import Session
        Session(model=qwen_dir(MLX_MODEL))
    else:
        print(f"第二步：装 qwen-asr 和 CUDA 版 PyTorch、下模型 {CUDA_MODEL}（约 4.7 GB）……", flush=True)
        r = subprocess.run(cuda_cmd("--cuda-install"), stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise EnvProblem("qwen-asr（CUDA）没装好")
    print("两步都装好了", flush=True)


def selfcheck() -> None:
    run_step1("--自检", offline=True)
    backend = step2_backend()
    if backend == "none":
        print("funasr 两步法：这台电脑只跑第一步（没有 Apple 芯片或 NVIDIA 显卡）")
        return
    if backend == "mlx":
        import importlib.util
        if importlib.util.find_spec("mlx_qwen3_asr") is None:
            raise EnvProblem("mlx-qwen3-asr 没装")
        qwen_dir(MLX_MODEL, download=False)
    else:
        r = subprocess.run(cuda_cmd("--cuda-check", offline=True), stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
        if r.returncode != 0:
            raise EnvProblem("qwen-asr（CUDA）还没装好")
    print(f"funasr 两步法能用（第二步用 {backend}）")


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--cuda-step2"]:
            return rewrite_cuda_main(*argv[1:4])
        if argv[:1] == ["--cuda-install"]:
            import torch
            if not torch.cuda.is_available():
                raise EnvProblem("PyTorch 认不到显卡")
            qwen_dir(CUDA_MODEL)
            return 0
        if argv[:1] == ["--cuda-check"]:
            import importlib.util
            if not all(importlib.util.find_spec(m) for m in ("torch", "qwen_asr")):
                raise EnvProblem("qwen-asr 或 PyTorch 没装")
            qwen_dir(CUDA_MODEL, download=False)
            return 0
        if argv[:1] == ["--安装"]:
            install()
            return 0
        if argv[:1] == ["--自检"]:
            selfcheck()
            return 0
        if len(argv) != 2:
            print(__doc__)
            return 2
        lang = (os.environ.get("ASR_LANGUAGE") or "zh").lower()
        data = transcribe(Path(argv[0]), Path(argv[1]), lang)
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
