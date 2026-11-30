"""阶段 0.4 图片试验入口。每个案例从原始字节打开独立副本。"""

from __future__ import annotations

import argparse
import json
import logging
import platform
import sys
from pathlib import Path

import pikepdf
import pymupdf
from spikes.image_report import write_report
from spikes.image_trial import (
    ASPECT_MODE,
    ASPECT_NOTE,
    OPERATIONS,
    TrialSpec,
    build_curved_clip,
    build_repeated_image,
    run_case,
)

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "corpus" / "synthetic"
MATRIX_FILES = (
    "text_over_image.pdf",
    "clipped_image.pdf",
    "inline_image.pdf",
    "shared_image.pdf",
)
logger = logging.getLogger(__name__)


def cases(corpus: Path) -> list[tuple[bytes, TrialSpec]]:
    """16 个语料案例、同名图片回归和一条安全拒绝。"""
    planned: list[tuple[bytes, TrialSpec]] = []
    for name in MATRIX_FILES:
        data = (corpus / name).read_bytes()
        for operation in OPERATIONS:
            planned.append((data, TrialSpec(name, 0, 0, operation, "matrix")))
    repeated = build_repeated_image()
    planned.append((repeated, TrialSpec("repeated_image.pdf", 0, 0, "delete", "regression")))
    planned.append((repeated, TrialSpec("repeated_image.pdf", 0, 1, "replace", "regression")))
    planned.append((build_curved_clip(), TrialSpec("curved_clip.pdf", 0, 0, "move", "refusal")))
    return planned


def run_all(out_dir: Path, corpus: Path = CORPUS) -> list[dict]:
    """执行全部案例，写出 HTML 和 results.json。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for data, spec in cases(corpus):
        logger.info("开始 %s 第 %s 页 %s", spec.file_name, spec.page_index + 1, spec.operation)
        row = run_case(data, spec, out_dir / "images", out_dir / "reopen")
        logger.info("%s %s", row["status"], row["reason"] or "通过")
        rows.append(row)
    summary = _summary(rows)
    write_report(out_dir, summary, rows)
    payload = {"summary": summary, "cases": rows}
    (out_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return rows


def _summary(rows: list[dict]) -> dict:
    counts = {"pass": 0, "fail": 0, "refused": 0}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    matrix = [row for row in rows if row["group"] == "matrix"]
    return {
        "passed": counts.get("pass", 0),
        "failed": counts.get("fail", 0),
        "refused": counts.get("refused", 0),
        "matrix_passed": sum(row["status"] == "pass" for row in matrix),
        "matrix_total": len(matrix),
        "aspect_ratio": ASPECT_MODE,
        "python": sys.version.split()[0],
        "pymupdf": pymupdf.version[0]
        if isinstance(pymupdf.version, tuple)
        else str(pymupdf.version),
        "pikepdf": pikepdf.__version__,
        "platform": platform.platform(),
        "notes": [
            "四份合成样本各做移动、缩放、删除、替换。移动是未旋转页面坐标向右 60 pt、向下 40 pt。",
            "缩放以该次图片放置框的中心为原点，均匀缩小到 0.5 倍。",
            ASPECT_NOTE,
            "repeated_image.pdf 由试验程序生成：同一页、同一个资源名绘制两次。",
            "curved_clip.pdf 的裁剪路径含曲线，应安全拒绝且不改文档。",
            "撤销和重做在工作文档序列化之前验证。保存使用副本，非增量保存后重开并逐页比较。",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 0.4 图片移动、缩放、删除和替换试验")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "phase04" / "visual")
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    rows = run_all(args.out, args.corpus)
    failed = [row for row in rows if row["status"] == "fail"]
    print(f"报告：{args.out / 'index.html'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
