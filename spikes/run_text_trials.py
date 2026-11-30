"""阶段 0.2 / 0.3 本地试验入口。原始文件只读，每项修改使用独立内存文档。"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from functools import lru_cache
from multiprocessing import freeze_support, get_context
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image
from spikes.source_glyphs import SourceIndex, index_source_glyphs
from spikes.text_trial import Target, TrialFailure, apply_trial, iter_targets
from spikes.trial_integrity import IntegrityFailure, SharedPageIndex, check_saved_copy
from spikes.trial_visual import compare, neighbor_strokes_changed, render_baseline, write_report

ROOT = Path(__file__).resolve().parents[1]
FONT_DIR = ROOT / "assets/fonts"
MODES = ("same", "short", "long", "mixed")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Sample:
    path: Path
    file_id: str
    group: str


@dataclass(frozen=True)
class Batch:
    sample: Sample
    start: int
    end: int
    output: Path


def load_samples(manifest: Path | None) -> list[Sample]:
    folder = ROOT / "tests/corpus/synthetic"
    samples = [Sample(path, path.stem, "synthetic") for path in sorted(folder.glob("*.pdf"))]
    if manifest:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        samples.extend(
            Sample(ROOT / item["path"], item["file_id"], item["group"]) for item in data["samples"]
        )
    return samples


@lru_cache(maxsize=1)
def baseline(path: Path) -> tuple[bytes, pymupdf.Document, SharedPageIndex]:
    data = path.read_bytes()
    original = pymupdf.open(stream=data, filetype="pdf")
    return data, original, SharedPageIndex.build(original)


def modes_for(group: str, page: int, pages: int, block: int) -> tuple[str, ...]:
    """同文遍历全部段落，改字在合成集全测、真实集按首中末页首段取样。"""
    if group == "synthetic" or (block == 0 and page in (0, pages // 2, pages - 1)):
        return MODES
    return ("same",)


def try_block(
    batch: Batch,
    data: bytes,
    shared: SharedPageIndex,
    page: pymupdf.Page,
    before_image: Image.Image,
    target: Target,
    mode: str,
    examples: set[tuple[str, str]],
    saved_modes: set[str],
    source_index: SourceIndex | None = None,
) -> dict[str, Any]:
    sample = batch.sample
    row = {
        "file_id": sample.file_id,
        "group": sample.group,
        "page": page.number + 1,
        "block": target.id,
        "mode": mode,
        "status": "fail",
        "reason": "",
    }
    stem = f"{sample.file_id}-{page.number}-{target.id}-{mode}"
    with pymupdf.open(stream=data, filetype="pdf") as working:
        bbox = target.bbox
        try:
            outcome = apply_trial(
                working, page.number, target, mode, FONT_DIR, source_index=source_index
            )
            bbox = outcome.bbox
            row.update(font_source=outcome.font_source, lines=outcome.lines)
            shared.check(working, page.number)
            result = compare(page, working[page.number], bbox, mode, before_image=before_image)
            row.update(result)
            origins = {g.start for line in target.rows for g in line.glyphs}
            changed_strokes = neighbor_strokes_changed(page, working[page.number], origins)
            if changed_strokes:
                row.update(
                    neighbor_strokes_changed=changed_strokes,
                    ok=False,
                    reason="邻段文字描边发生变化",
                )
            elif result["ok"]:
                if batch.start == 0 and mode not in saved_modes:
                    saved_modes.add(mode)
                    row["saved_check"] = False
                    row["saved_method"] = check_saved_copy(
                        working, page.number, batch.output / "scratch"
                    )
                    row["saved_check"] = True
                row["status"] = "pass"
        except TrialFailure as exc:
            row.update(status="readonly" if target.reason else "fail", reason=exc.reason)
        except IntegrityFailure as exc:
            row.update(reason=str(exc))
        except (ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase) as exc:
            row.update(reason=f"引擎异常 {type(exc).__name__}")
            logger.debug("引擎异常 %s", stem, exc_info=True)
        key = (mode, row["reason"] or ("outside-review" if row.get("outside_review") else "pass"))
        if key not in examples:
            # 保留可定位的首例，包括中途失败时内存副本所处的试验状态。
            result = compare(
                page,
                working[page.number],
                bbox,
                mode,
                batch.output / "images",
                stem,
                before_image=before_image,
            )
            if "images" in result:
                row["images"] = result["images"]
                row["image_state"] = (
                    "编辑成功或视觉比较时的副本"
                    if row.get("ok") is not None
                    else "中止或撤销后的工作副本"
                )
            examples.add(key)
        row["ok"] = row["status"] == "pass"
    return row


def run_batch(batch: Batch) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data, original, shared = baseline(batch.sample.path)
    rows, skipped = [], []
    examples: set[tuple[str, str]] = set()
    saved_modes: set[str] = set()
    for page_no in range(batch.start, batch.end):
        page = original[page_no]
        targets = iter_targets(page)
        if not targets:
            skipped.append(
                {"file_id": batch.sample.file_id, "page": page_no + 1, "reason": "无可提取文字段落"}
            )
            continue
        before_image = render_baseline(page)
        source_index = index_source_glyphs(page)
        for i, target in enumerate(targets):
            for mode in modes_for(batch.sample.group, page_no, len(original), i):
                rows.append(
                    try_block(
                        batch,
                        data,
                        shared,
                        page,
                        before_image,
                        target,
                        mode,
                        examples,
                        saved_modes=saved_modes,
                        source_index=source_index,
                    )
                )
    return rows, skipped


def write_json(path: Path, payload: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def run(samples: list[Sample], output: Path, jobs: int) -> None:
    for name in ("images", "scratch", "batches"):
        (output / name).mkdir(parents=True, exist_ok=True)
    batches, skipped, rows = [], [], []
    for sample in samples:
        with pymupdf.open(stream=sample.path.read_bytes(), filetype="pdf") as doc:
            if doc.needs_pass or not doc.permissions & pymupdf.PDF_PERM_MODIFY:
                skipped.append({"file_id": sample.file_id, "reason": "文档权限只读"})
                continue
            batches.extend(
                Batch(sample, i, min(i + 8, len(doc)), output) for i in range(0, len(doc), 8)
            )

    def record(batch: Batch, result: tuple[list[dict[str, Any]], list[dict[str, Any]]]) -> None:
        cases, omissions = result
        rows.extend(cases)
        skipped.extend(omissions)
        write_json(
            output / "batches" / f"{batch.sample.file_id}-{batch.start}.json",
            {"rows": cases, "skipped": omissions},
        )
        logger.info(
            "%s 页 %d–%d：%d 项", batch.sample.file_id, batch.start + 1, batch.end, len(cases)
        )

    if jobs == 1:
        for batch in batches:
            record(batch, run_batch(batch))
    else:
        with ProcessPoolExecutor(max_workers=jobs, mp_context=get_context("spawn")) as pool:
            futures = {pool.submit(run_batch, batch): batch for batch in batches}
            for future in as_completed(futures):
                record(futures[future], future.result())
    finish_report(samples, output, rows, skipped)


def finish_report(
    samples: list[Sample], output: Path, rows: list[dict], skipped: list[dict]
) -> None:
    """按全体尝试计数并生成索引。无文字页单独报告。"""
    rows.sort(
        key=lambda row: (row["file_id"], row["page"], str(row["block"]), MODES.index(row["mode"]))
    )
    counts = Counter((r["group"], r["mode"], r["status"]) for r in rows)
    goals = []
    for group, label, goal in (("synthetic", "合成", 1.0), ("common", "常见真实", 0.9)):
        total = sum(n for (g, mode, _), n in counts.items() if g == group and mode == "same")
        if total:
            passed = counts[group, "same", "pass"]
            rate = passed / total
            verdict = "达标" if rate >= goal else "未达标"
            goals.append(
                f"{label}同文回写 {passed}/{total}（{rate:.2%}），目标 {goal:.0%}，{verdict}。"
            )
    summary = {
        "samples": [s.file_id for s in samples],
        "skipped": skipped,
        "counts": [
            {"group": g, "mode": m, "status": s, "count": n}
            for (g, m, s), n in sorted(counts.items())
        ],
        "notes": [
            *goals,
            "同文回写逐页遍历提取的段落。失败和只读段落计入分母。无文字页单列。",
            "改字覆盖全部合成段落，真实文件取首、中、末页的首个段落，每个执行三种改写。",
            "部分失败案例的图像显示试验中止时的内存状态。每项试验结束即丢弃工作副本。",
            "每份文件前八页内，每种模式首个通过内存核验的案例另做完整保存、重开、逐页核验。",
            f"输入 {len(samples)} 份，记录 {len(rows)} 项段落试验，"
            f"另有 {len(skipped)} 个无文字页或只读文档。",
        ],
    }
    write_json(output / "results.json", {"summary": summary, "rows": rows})
    write_report(output, summary, rows)
    logger.info("报告 %s", output / "index.html")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="真实样本来源清单")
    parser.add_argument("--out", type=Path, default=ROOT / "reports/visual")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--file", action="append", help="只复测指定 file_id")
    args = parser.parse_args()
    samples = load_samples(args.manifest)
    if args.file:
        samples = [s for s in samples if s.file_id in args.file]
        if set(args.file) != {s.file_id for s in samples}:
            parser.error("未找到指定样本")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    run(samples, args.out.resolve(), args.jobs)


if __name__ == "__main__":
    freeze_support()
    main()
