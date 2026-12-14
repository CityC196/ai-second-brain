# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "funasr>=1.4.29,<2",
#   "torch",
#   "torchaudio",
#   "modelscope",
#   "soundfile",
# ]
# ///
"""FunASR 本地转写引擎（默认），模型从 ModelScope 下（国内直连），不要任何账号。

两种模型（环境变量 ASR_FUNASR_MODEL 选）：
- paraformer（默认）：FSMN-VAD 切段 + Paraformer-zh 识别 + CT-Punc 标点 + CAM++ 分说话人，按句标说话人。
  模型约 2.1 GB。合成的多人对话上说话人基本全对；英文术语弱，可用 ASR_HOTWORDS 补。
- sensevoice：FSMN-VAD + SenseVoiceSmall + CAM++，模型约 1 GB、更快；说话人按字的时间戳对到声纹段上再断句。

由 转写.py 调用：uv run --python 3.12 funasr_引擎.py <16k 单声道 wav> <输出 json>
  --安装   下好模型并试跑一次
  --自检   几秒内看依赖和模型在不在，不加载模型
环境变量：ASR_LANGUAGE（zh / en / auto…）、ASR_SPK（1 分说话人，0 不分）、ASR_HOTWORDS（热词，逗号隔开，只 paraformer 用）、
  ASR_DEVICE（默认有 NVIDIA 用 cuda:0，否则 cpu）、ASR_THREADS（CPU 线程数，默认 4）
退出码：0 成功；10 这个文件有问题；11 环境有问题（没装好、模型下不下来）
输出 json：{"engine": {...}, "duration_sec": 秒, "segments": [{"start", "end", "speaker", "text"}]}
"""
from __future__ import annotations

import bisect
import json
import logging
import os
import re
import sys
from pathlib import Path

SENSEVOICE = "iic/SenseVoiceSmall"
PARAFORMER = "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch"  # paraformer-zh，支持热词
PUNC_MODEL = "iic/punc_ct-transformer_cn-en-common-vocab471067-large"  # ct-punc
VAD_MODEL = "iic/speech_fsmn_vad_zh-cn-16k-common-pytorch"
SPK_MODEL = "iic/speech_campplus_sv_zh-cn_16k-common"
VARIANTS = {"paraformer": (PARAFORMER, VAD_MODEL, PUNC_MODEL, SPK_MODEL), "sensevoice": (SENSEVOICE, VAD_MODEL, SPK_MODEL)}
SR = 16000
END_PUNCT = set("。！？!?；;…")
PUNCT = set("，,、。！？!?；;：:…") | {"."}
GAP_SPLIT = 1.0  # 相邻两个字隔了这么多秒就另起一句
TAG_RE = re.compile(r"<\|[^|]*\|>")


class EnvProblem(Exception):
    pass


class FileProblem(Exception):
    pass


# ---------- 纯函数（测试直接调） ----------

def align(text: str, words: list[str]) -> list[tuple[int, int]] | None:
    """把逐字结果对回带标点、空格的原文，拿到每个字在原文里的位置；对不上返回 None。"""
    pos, spans = 0, []
    low = text.lower()
    for w in words:
        w2 = w.replace("▁", "").strip().lower()
        if not w2:
            spans.append((pos, pos))
            continue
        i = low.find(w2, pos)
        if i < 0 or i - pos > 8:
            return None
        spans.append((i, i + len(w2)))
        pos = i + len(w2)
    return spans


def join_tokens(tokens: list[str]) -> str:
    """对不回原文时的兜底拼接：英文单词之间留空格，其余直接连。"""
    out = ""
    for t in tokens:
        t = t.replace("▁", " ").strip()
        if out and t and re.match(r"[A-Za-z]", t) and re.search(r"[A-Za-z]$", out) and len(t) > 1:
            out += " "
        out += t
    return out


def speaker_at(turns: list[list], t: float):
    """时间点 t（秒）落在哪个说话人段里；落在空隙里就找最近的。"""
    if not turns:
        return None
    starts = [x[0] for x in turns]
    i = bisect.bisect_right(starts, t) - 1
    if i >= 0 and turns[i][0] <= t <= turns[i][1]:
        return turns[i][2]
    cands = [turns[j] for j in (i, i + 1) if 0 <= j < len(turns)]
    return min(cands, key=lambda x: min(abs(t - x[0]), abs(t - x[1])))[2]


def smooth_runs(labels: list, stamps: list[tuple[float, float]], min_tokens: int = 3, min_sec: float = 0.8) -> list:
    """把夹在中间、又短又少的说话人片段并进前一段，免得一句话被切碎。"""
    if not labels:
        return labels
    labels = list(labels)
    changed = True
    while changed:
        changed = False
        runs, i = [], 0
        while i < len(labels):
            j = i
            while j < len(labels) and labels[j] == labels[i]:
                j += 1
            runs.append((i, j))
            i = j
        if len(runs) < 2:
            break
        for k, (a, b) in enumerate(runs):
            dur = stamps[b - 1][1] - stamps[a][0]
            if b - a < min_tokens and dur < min_sec:
                new = labels[runs[k - 1][0]] if k > 0 else labels[runs[k + 1][0]]
                for x in range(a, b):
                    labels[x] = new
                changed = True
                break
    return labels


def segments_from_words(text: str, words: list[str], stamps_ms: list, turns: list[list] | None) -> list[dict]:
    """逐字结果 → 句子：在句末标点、长停顿、换说话人的地方断开。turns 为 None 表示不分说话人。"""
    clean = TAG_RE.sub("", text)
    spans = align(clean, words)
    stamps = [(s / 1000.0, e / 1000.0) for s, e in stamps_ms]
    # 先按标点和停顿切句
    groups, cur = [], []
    for k, w in enumerate(words):
        if cur and stamps[k][0] - stamps[cur[-1]][1] > GAP_SPLIT and w.strip() not in PUNCT:
            groups.append(cur)
            cur = []
        cur.append(k)
        if w.strip() in END_PUNCT:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    # 再按说话人切
    pieces = []
    for g in groups:
        if turns is None:
            pieces.append((g, None))
            continue
        labs = [speaker_at(turns, (stamps[k][0] + stamps[k][1]) / 2) for k in g]
        labs = smooth_runs(labs, [stamps[k] for k in g])
        start = 0
        for x in range(1, len(g) + 1):
            if x == len(g) or labs[x] != labs[start]:
                pieces.append((g[start:x], labs[start]))
                start = x
    out = []
    for idx, spk in pieces:
        if spans:
            a, b = spans[idx[0]][0], spans[idx[-1]][1]
            body = clean[a:b].strip()
        else:
            body = join_tokens([words[k] for k in idx])
        if not body or all(c in PUNCT or c.isspace() for c in body):
            if out and body:
                out[-1]["text"] += body.strip()
            continue
        out.append({"start": round(stamps[idx[0]][0], 2), "end": round(stamps[idx[-1]][1], 2),
                    "speaker": None if spk is None else int(spk), "text": body})
    return out


# ---------- 模型 ----------

def device() -> str:
    if os.environ.get("ASR_DEVICE"):
        return os.environ["ASR_DEVICE"]
    import torch
    return "cuda:0" if torch.cuda.is_available() else "cpu"


def quiet():
    logging.disable(logging.WARNING)
    os.environ.setdefault("MODELSCOPE_LOG_LEVEL", "40")
    os.environ.setdefault("TQDM_DISABLE", "1")


def threads() -> int:
    # 苹果 M 系列开多了会用上能效核，反而慢：默认 4 个线程
    return int(os.environ.get("ASR_THREADS") or min(4, os.cpu_count() or 4))


def local_model(mid: str) -> str:
    """模型在本机的目录；没下过就从 ModelScope 下。用本地目录加载，平时不用联网。"""
    from modelscope import snapshot_download
    try:
        return snapshot_download(mid, local_files_only=True)
    except Exception:
        pass
    try:
        return snapshot_download(mid)
    except Exception as e:
        raise EnvProblem(f"模型 {mid} 下不下来：{e}") from e


def load(model_id: str, dev: str, **kw):
    from funasr import AutoModel
    try:
        return AutoModel(model=local_model(model_id), device=dev, disable_update=True, disable_pbar=True,
                         log_level="ERROR", ncpu=threads(), **kw)
    except EnvProblem:
        raise
    except Exception as e:
        raise EnvProblem(f"加载模型 {model_id} 失败：{e}") from e


def diarize(audio, vad_ms: list, dev: str) -> list[list]:
    """CAM++ 每 1.5 秒取一个声纹，聚类后得到 [[开始秒, 结束秒, 说话人], ...]。"""
    import numpy as np
    import torch
    from funasr.models.campplus.cluster_backend import ClusterBackend
    from funasr.models.campplus.utils import postprocess, sv_chunk

    spk = load(SPK_MODEL, dev)
    segs = [[s / 1000.0, e / 1000.0, audio[int(s * SR / 1000):int(e * SR / 1000)]] for s, e in vad_ms if e - s >= 200]
    chunks = sv_chunk(segs)
    if len(chunks) < 2:
        return [[c[0], c[1], 0] for c in chunks]
    # 一个一个算比凑批快（凑批要补零）
    res = spk.generate(input=[c[2] for c in chunks], batch_size=1, disable_pbar=True)
    embs = [r["spk_embedding"].reshape(-1, r["spk_embedding"].shape[-1]) for r in res]
    x = torch.cat(embs, dim=0).cpu().numpy()
    if x.shape[0] != len(chunks):
        raise FileProblem(f"声纹数和片段数对不上（{x.shape[0]} / {len(chunks)}）")
    labels = ClusterBackend(merge_thr=0.78, max_num_spks=15)(x, oracle_num=None)
    return [[float(a), float(b), int(c)] for a, b, c in postprocess(chunks, None, np.asarray(labels), x)]


def variant() -> str:
    v = (os.environ.get("ASR_FUNASR_MODEL") or "paraformer").lower()
    if v not in VARIANTS:
        raise EnvProblem(f"ASR_FUNASR_MODEL 只能是 {' / '.join(VARIANTS)}，现在是 {v}")
    return v


def segments_from_sentences(sentences: list[dict]) -> list[dict]:
    """Paraformer 流水线的 sentence_info（毫秒）→ 统一的片段。"""
    out = []
    for s in sentences:
        text = TAG_RE.sub("", str(s.get("sentence") or s.get("text") or "")).strip()
        if text:
            spk = s.get("spk")
            out.append({"start": round(s["start"] / 1000.0, 2), "end": round(s["end"] / 1000.0, 2),
                        "speaker": None if spk is None else int(spk), "text": text})
    return out


def transcribe_paraformer(wav: Path, want_spk: bool) -> dict:
    quiet()
    try:
        import funasr
        import soundfile as sf
    except ImportError as e:
        raise EnvProblem(f"依赖没装好：{e}") from e
    dev = device()
    try:
        info = sf.info(str(wav))
    except Exception as e:
        raise FileProblem(f"读不了音频：{e}") from e
    kw = {"vad_model": local_model(VAD_MODEL), "vad_kwargs": {"max_single_segment_time": 30000},
          "punc_model": local_model(PUNC_MODEL)}
    if want_spk:
        kw["spk_model"] = local_model(SPK_MODEL)
    model = load(PARAFORMER, dev, **kw)
    gen = {"input": str(wav), "batch_size_s": 300, "disable_pbar": True, "sentence_timestamp": True}
    hot = [w.strip() for w in re.split(r"[,，\n]", os.environ.get("ASR_HOTWORDS", "")) if w.strip()]
    if hot:
        gen["hotword"] = " ".join(hot)
    try:
        res = model.generate(**gen)
    except Exception as e:
        raise FileProblem(f"识别出错：{e}") from e
    r = res[0] if res else {}
    segs = segments_from_sentences(r.get("sentence_info") or [])
    if not segs and str(r.get("text", "")).strip():
        segs = [{"start": 0.0, "end": round(info.duration, 2), "speaker": None, "text": str(r["text"]).strip()}]
    if not want_spk:
        for x in segs:
            x["speaker"] = None
    return {"engine": {"name": "funasr", "asr_model": PARAFORMER, "spk_model": SPK_MODEL if want_spk else None,
                       "version": getattr(funasr, "__version__", ""), "device": dev},
            "duration_sec": round(info.duration, 2), "diarized": want_spk, "segments": segs}


def transcribe(wav: Path, lang: str, want_spk: bool) -> dict:
    if variant() == "paraformer":
        data = transcribe_paraformer(wav, want_spk)
        data["language"] = lang
        return data
    return transcribe_sensevoice(wav, lang, want_spk)


def transcribe_sensevoice(wav: Path, lang: str, want_spk: bool) -> dict:
    quiet()
    try:
        import funasr
        import soundfile as sf
    except ImportError as e:
        raise EnvProblem(f"依赖没装好：{e}") from e
    dev = device()
    try:
        audio, sr = sf.read(str(wav), dtype="float32")
    except Exception as e:
        raise FileProblem(f"读不了音频：{e}") from e
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1)
    if sr != SR:
        raise FileProblem(f"采样率是 {sr}，要 16000")
    duration = len(audio) / SR
    vad = load(VAD_MODEL, dev)
    asr = load(SENSEVOICE, dev, vad_model=local_model(VAD_MODEL), vad_kwargs={"max_single_segment_time": 30000})
    try:
        vad_ms = [list(x) for x in (vad.generate(input=str(wav), disable_pbar=True)[0].get("value") or [])]
        res = asr.generate(input=str(wav), language=lang, use_itn=True, batch_size_s=300, output_timestamp=True,
                           disable_pbar=True)
    except Exception as e:
        raise FileProblem(f"识别出错：{e}") from e
    r = res[0] if res else {}
    text, words, stamps = r.get("text", ""), r.get("words") or [], r.get("timestamp") or []
    turns = None
    if want_spk and vad_ms and words:
        try:
            turns = diarize(audio, vad_ms, dev)
        except (EnvProblem, FileProblem):
            raise
        except Exception as e:
            raise FileProblem(f"分说话人出错：{e}") from e
    if words and len(words) == len(stamps):
        segs = segments_from_words(text, words, stamps, turns)
    elif TAG_RE.sub("", text).strip():
        segs = [{"start": 0.0, "end": round(duration, 2), "speaker": None, "text": TAG_RE.sub("", text).strip()}]
    else:
        segs = []
    return {
        "engine": {"name": "funasr", "asr_model": SENSEVOICE, "spk_model": SPK_MODEL if turns is not None else None,
                   "version": getattr(funasr, "__version__", ""), "device": dev},
        "language": lang, "duration_sec": round(duration, 2), "diarized": turns is not None, "segments": segs,
    }


def model_dir(mid: str) -> Path | None:
    from modelscope import snapshot_download
    try:
        p = Path(snapshot_download(mid, local_files_only=True))
    except Exception:
        return None
    return p if p.exists() and any(p.iterdir()) else None


def install() -> None:
    from modelscope import snapshot_download
    models = VARIANTS[variant()]
    for i, mid in enumerate(models, 1):
        print(f"[{i}/{len(models)}] 下载模型 {mid}（已下过的会跳过）……", flush=True)
        try:
            snapshot_download(mid)
        except Exception as e:
            raise EnvProblem(f"模型 {mid} 下不下来：{e}") from e
    logging.disable(logging.WARNING)
    print("试跑一次……", flush=True)
    import numpy as np
    import soundfile as sf
    import tempfile
    probe = Path(tempfile.gettempdir()) / "funasr-试跑.wav"
    sf.write(str(probe), np.zeros(SR, dtype="float32"), SR)
    try:
        transcribe(probe, "auto", False)
    finally:
        probe.unlink(missing_ok=True)
    print(f"装好了（设备：{device()}）", flush=True)


def selfcheck() -> None:
    import importlib.util
    missing = [m for m in ("funasr", "torch", "modelscope", "soundfile") if importlib.util.find_spec(m) is None]
    if missing:
        raise EnvProblem(f"缺依赖：{', '.join(missing)}")
    quiet()
    v = variant()
    lacking = [m for m in VARIANTS[v] if model_dir(m) is None]
    if lacking:
        raise EnvProblem(f"模型还没下：{', '.join(lacking)}")
    dev = os.environ.get("ASR_DEVICE") or ("GPU" if _has_cuda() else "CPU")
    print(f"funasr 本地转写（{v}），模型已下好，用 {dev}")


def _has_cuda() -> bool:
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--安装"]:
            install()
            return 0
        if argv[:1] == ["--自检"]:
            selfcheck()
            return 0
        if len(argv) != 2:
            print(__doc__)
            return 2
        lang = (os.environ.get("ASR_LANGUAGE") or "auto").lower()
        lang = lang if lang in {"zh", "en", "yue", "ja", "ko", "auto"} else "auto"
        data = transcribe(Path(argv[0]), lang, os.environ.get("ASR_SPK", "1") == "1")
        Path(argv[1]).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    except EnvProblem as e:
        print(f"错误：{e}", file=sys.stderr)
        return 11
    except FileProblem as e:
        print(f"错误：{e}", file=sys.stderr)
        return 10
    except Exception as e:  # 没料到的，多半跟这个文件有关
        print(f"错误：{type(e).__name__}: {e}", file=sys.stderr)
        return 10


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
