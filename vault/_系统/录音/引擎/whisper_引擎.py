# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "faster-whisper>=1.1",
# ]
# ///
"""faster-whisper 本地转写引擎：给英文为主的用户。中文会议比 funasr 差不少（见 说明.md），不分说话人。

由 转写.py 调用：uv run --python 3.12 whisper_引擎.py <16k 单声道 wav> <输出 json>；--安装 下模型，--自检 几秒内看在不在。
环境变量：ASR_LANGUAGE（zh / en / auto…）、ASR_HOTWORDS（当提示词）、WHISPER_MODEL（默认 large-v3-turbo，
  电脑慢可换 small）、ASR_DEVICE（cuda / cpu）。模型从 Hugging Face 下；连不上时自动走 hf-mirror.com。
退出码：0 成功；10 这个文件有问题；11 环境有问题
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

MODEL = os.environ.get("WHISPER_MODEL") or "large-v3-turbo"


class EnvProblem(Exception):
    pass


def use_mirror_if_needed() -> None:
    """国内连不上 huggingface.co 时改走镜像（要在导入 huggingface_hub 之前设）。"""
    if os.environ.get("HF_ENDPOINT"):
        return
    try:
        urllib.request.urlopen("https://huggingface.co", timeout=5)
    except Exception:
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"


def pick_device() -> tuple[str, str]:
    dev = os.environ.get("ASR_DEVICE")
    if not dev:
        try:
            import ctranslate2
            dev = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            dev = "cpu"
    return dev, ("float16" if dev.startswith("cuda") else "int8")


def load(download: bool = True):
    use_mirror_if_needed()
    try:
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model
    except ImportError as e:
        raise EnvProblem(f"依赖没装好：{e}") from e
    try:
        path = download_model(MODEL, local_files_only=not download)
    except Exception as e:
        raise EnvProblem(f"模型 {MODEL} {'下不下来' if download else '还没下'}：{e}") from e
    dev, ct = pick_device()
    try:
        return WhisperModel(path, device=dev, compute_type=ct), dev
    except Exception:
        if dev == "cpu":
            raise
        return WhisperModel(path, device="cpu", compute_type="int8"), "cpu"  # CUDA 库不全时退回 CPU


def read_wav(wav: Path):
    """输入已经是 16kHz 单声道 16 位 wav：自己读成数组，不走 PyAV 解码（新版 PyAV 和 faster-whisper 对不上）。"""
    import wave

    import numpy as np
    with wave.open(str(wav), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("要 16kHz 单声道 16 位 wav")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype("float32") / 32768.0


def transcribe(wav: Path, lang: str) -> dict:
    model, dev = load()
    lang = None if lang == "auto" else lang
    hot = os.environ.get("ASR_HOTWORDS", "").strip()
    prompt = ("以下是普通话的句子。" if lang == "zh" else "") + (f"可能出现的词：{hot}" if hot else "")
    segs, info = model.transcribe(read_wav(wav), language=lang, vad_filter=True, beam_size=5, initial_prompt=prompt or None)
    out = [{"start": round(s.start, 2), "end": round(s.end, 2), "speaker": None, "text": s.text.strip()} for s in segs if s.text.strip()]
    import faster_whisper
    return {"engine": {"name": "whisper", "asr_model": MODEL, "spk_model": None, "version": faster_whisper.__version__, "device": dev},
            "language": info.language, "duration_sec": round(info.duration, 2), "diarized": False, "segments": out}


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--安装"]:
            print(f"下载模型 {MODEL}（已下过的会跳过）……", flush=True)
            _, dev = load()
            print(f"装好了（设备：{dev}）")
            return 0
        if argv[:1] == ["--自检"]:
            import importlib.util
            if importlib.util.find_spec("faster_whisper") is None:
                raise EnvProblem("faster-whisper 没装")
            from faster_whisper.utils import download_model
            try:
                download_model(MODEL, local_files_only=True)
            except Exception as e:
                raise EnvProblem(f"模型 {MODEL} 还没下") from e
            print(f"faster-whisper 本地转写（{MODEL}），模型已下好")
            return 0
        if len(argv) != 2:
            print(__doc__)
            return 2
        data = transcribe(Path(argv[0]), (os.environ.get("ASR_LANGUAGE") or "auto").lower())
        Path(argv[1]).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    except EnvProblem as e:
        print(f"错误：{e}", file=sys.stderr)
        return 11
    except Exception as e:
        print(f"错误：{type(e).__name__}: {e}", file=sys.stderr)
        return 10


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
