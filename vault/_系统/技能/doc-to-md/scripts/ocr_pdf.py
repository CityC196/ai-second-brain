# /// script
# requires-python = ">=3.10,<3.13"
# dependencies = ["pypdfium2>=4", "pillow", "rapidocr_onnxruntime>=1.3,<2"]
# ///
"""扫描件 PDF（没有文字层）一页页 OCR 成文字，打到屏幕上。fallback.py 碰到扫描件时调它，也可以单独用。

用 pypdfium2 把每页渲染成图，再用 RapidOCR（和 image-ingest 技能同一个）认字。离线、不用显卡；第一次运行 uv 会装约 200MB 依赖，
国内先设镜像（UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple）。

用法：uv run _系统/技能/doc-to-md/scripts/ocr_pdf.py <文件.pdf> [--最多 <页数>]    默认最多认 50 页，后面的跳过并注明
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "image-ingest" / "scripts"))
from ocr import order_lines  # noqa: E402  按行排好认出来的字，和截图入库一个写法

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="扫描件 PDF 认字")
    ap.add_argument("pdf")
    ap.add_argument("--最多", dest="most", type=int, default=50)
    a = ap.parse_args(argv)
    import numpy as np
    import pypdfium2 as pdfium
    from rapidocr_onnxruntime import RapidOCR

    engine = RapidOCR()
    pdf = pdfium.PdfDocument(a.pdf)
    total = len(pdf)
    for i in range(min(total, a.most)):
        img = pdf[i].render(scale=2).to_pil().convert("RGB")
        result, _ = engine(np.array(img))
        lines = order_lines([(r[0], r[1], float(r[2])) for r in (result or [])])
        print(f"## 第 {i + 1} 页\n\n" + ("\n".join(lines) if lines else "（这一页没认出字）") + "\n", flush=True)
    if total > a.most:
        print(f"（后面还有 {total - a.most} 页没认，要认全加 --最多 {total}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
