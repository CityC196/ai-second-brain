# /// script
# requires-python = ">=3.10,<3.13"
# dependencies = ["rapidocr_onnxruntime>=1.3,<2"]
# ///
"""离线 OCR 备选：模型看不了图时，用 RapidOCR（PaddleOCR 的模型转成 ONNX，中文好、不用显卡、模型随包带）认字。

用法（在库根目录运行；第一次会从 PyPI 装依赖，国内先设镜像，见 ../references/离线识字.md）：
  uv run _系统/技能/image-ingest/scripts/ocr.py <图片…> [--out <文件.md>]
输出：每张图一节，按从上到下、从左到右排好的文字；把握不大的字后面标「（?）」。
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

LOW = 0.6


def order_lines(items: list[tuple[list, str, float]]) -> list[str]:
    """[(四个角的坐标, 文字, 置信度)] → 按行排好的文字。同一行（纵向中心接近）的框从左到右拼起来。"""
    boxes = []
    for box, text, score in items:
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        boxes.append({"y": (min(ys) + max(ys)) / 2, "h": max(ys) - min(ys), "x": min(xs),
                      "t": text + ("（?）" if score < LOW else "")})
    if not boxes:
        return []
    tol = max(4.0, statistics.median(b["h"] for b in boxes) * 0.5)
    boxes.sort(key=lambda b: b["y"])
    lines: list[list[dict]] = []
    for b in boxes:
        if lines and abs(b["y"] - statistics.mean(x["y"] for x in lines[-1])) <= tol:
            lines[-1].append(b)
        else:
            lines.append([b])
    return ["  ".join(x["t"] for x in sorted(line, key=lambda x: x["x"])) for line in lines]


def recognize(path: Path) -> list[str]:
    from rapidocr_onnxruntime import RapidOCR  # 用到才导入，测试时不用装

    engine = getattr(recognize, "_engine", None) or RapidOCR()
    recognize._engine = engine
    result, _ = engine(str(path))
    return order_lines([(r[0], r[1], float(r[2])) for r in (result or [])])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="离线 OCR")
    ap.add_argument("images", nargs="+")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    parts = []
    for img in map(Path, a.images):
        if not img.exists():
            parts.append(f"## {img.name}\n\n（找不到这个文件）\n")
            continue
        lines = recognize(img)
        parts.append(f"## {img.name}\n\n" + ("\n".join(lines) if lines else "（没认出字）") + "\n")
    text = "\n".join(parts)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"写进了 {a.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
