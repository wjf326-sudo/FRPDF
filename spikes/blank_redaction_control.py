"""对空白框执行仅删文字的 redaction，记录可见像素和描边变化。页码从 1 起算。"""

from __future__ import annotations

import argparse
import io
import json
import logging
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pikepdf
import pymupdf
from PIL import Image, ImageChops
from spikes.trial_visual import CHANNEL_TOLERANCE, DPI, PIXEL_MASK, _max_channel


def _pixels(page: pymupdf.Page, annots: bool = False) -> Image.Image:
    pix = page.get_pixmap(dpi=DPI, annots=annots, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)


def _diff(before: Image.Image, after: Image.Image) -> Image.Image:
    return _max_channel(ImageChops.difference(before, after)).point(PIXEL_MASK)


def _pixel_box(page: pymupdf.Page, rect: pymupdf.Rect) -> tuple[int, int, int, int]:
    return tuple((rect * page.rotation_matrix * pymupdf.Matrix(DPI / 72, DPI / 72)).irect)


def _without_page_text(page: pymupdf.Page) -> Image.Image:
    """对单页的诊断副本隐藏文本绘制，保留图片和矢量。调用方已确认无 Form。"""
    with pymupdf.open() as single:
        single.insert_pdf(page.parent, from_page=page.number, to_page=page.number, annots=False)
        payload = single.tobytes()
    with pikepdf.open(io.BytesIO(payload)) as pdf:
        pg = pdf.pages[0]
        instructions = []
        for instruction in pikepdf.parse_content_stream(pg):
            if str(instruction.operator) in {"Tj", "TJ", "'", '"'}:
                instructions.append(([3], pikepdf.Operator("Tr")))
            instructions.append(instruction)
        pg.Contents = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        result = io.BytesIO()
        pdf.save(result)
    with pymupdf.open(stream=result.getvalue(), filetype="pdf") as hidden:
        return _pixels(hidden[0])


def control(
    data: bytes, sample: str, page_number: int, box: pymupdf.Rect, *, native: bool = False
) -> dict[str, Any]:
    """只在内存副本上操作，返回去除文本和字形内容后的汇总指标。"""
    with (
        pymupdf.open(stream=data, filetype="pdf") as original,
        pymupdf.open(stream=data, filetype="pdf") as working,
        ExitStack() as snapshots,
    ):
        if not 1 <= page_number <= original.page_count:
            raise ValueError(f"{sample} 的页码 {page_number} 超出范围")
        if original.needs_pass or not original.permissions & pymupdf.PDF_PERM_MODIFY:
            raise ValueError(f"{sample} 需要密码或限制编辑")
        old_page, page = original[page_number - 1], working[page_number - 1]
        before, old = _pixels(old_page), old_page.get_texttrace()
        region = _pixel_box(old_page, box)
        if box.is_empty or not (old_page.rect * old_page.derotation_matrix).contains(box):
            raise ValueError("对照框须完整位于页面内")
        extrema = before.crop(region).getextrema()
        glyph_hits = sum(
            pymupdf.Rect(ch[3]).intersects(box) for span in old for ch in span["chars"]
        )
        if glyph_hits or any(lo != 255 or hi != 255 for lo, hi in extrema):
            raise ValueError(f"{sample} 第 {page_number} 页对照框须为白底且没有文字")
        if any(page.annots(types=[pymupdf.PDF_ANNOT_REDACT]) or []):
            raise ValueError("页面已有待执行的涂销标注")
        working.journal_enable()
        working.journal_start_op("空白涂销控制试验")
        try:
            page.add_redact_annot(box, fill=False, cross_out=False)
            annot_only = _diff(before, _pixels(page)).histogram()[255]
            annot_visible = _diff(_pixels(old_page, True), _pixels(page, True)).histogram()[255]
            if native:
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_NONE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                )
            else:
                from spikes.stroke_redaction import apply_text_redactions

                apply_text_redactions(page)
        finally:
            working.journal_stop_op()
        if page.rotation:
            copied = snapshots.enter_context(pymupdf.open(stream=working.tobytes(), filetype="pdf"))
            page = copied[page_number - 1]
        new = page.get_texttrace()
        mask = _diff(before, _pixels(page))
        inside = mask.crop(region).histogram()[255]
        changed = mask.histogram()[255]
        changed_box = mask.getbbox()
        field_changes: Counter[str] = Counter()
        widths: Counter[tuple[float, float]] = Counter()
        affected_glyphs = 0
        if len(old) == len(new):
            for first, last in zip(old, new, strict=True):
                field_changes.update(key for key in first if first[key] != last[key])
                if first["type"] == last["type"] == 1 and first["linewidth"] != last["linewidth"]:
                    widths[round(first["linewidth"], 6), round(last["linewidth"], 6)] += 1
                    affected_glyphs += len(first["chars"])
                    bounds = pymupdf.Rect(first["bbox"]) + (-2, -2, 2, 2)
                    mask.paste(0, _pixel_box(page, bounds))
        hidden_diff = None
        if not old_page.get_xobjects() and not page.get_xobjects():
            hidden_diff = _diff(_without_page_text(old_page), _without_page_text(page)).histogram()[
                255
            ]
        return {
            "id": sample,
            "page": page_number,
            "box_pt": list(box),
            "box_rgb_extrema": extrema,
            "glyphs_intersecting_box": glyph_hits,
            "annotation_only_pixels_annots_off": annot_only,
            "annotation_only_pixels_annots_on": annot_visible,
            "changed_pixels_annots_off": changed,
            "changed_pixels_in_box": inside,
            "changed_pixels_outside_box": changed - inside,
            "changed_pixel_bounds": changed_box,
            "changed_pixels_annots_on": _diff(
                _pixels(old_page, True), _pixels(page, True)
            ).histogram()[255],
            "changed_pixels_after_hiding_text_without_forms": hidden_diff,
            "trace_spans_before_after": [len(old), len(new)],
            "changed_trace_field_counts": dict(field_changes) if len(old) == len(new) else None,
            "stroke_widths": [
                {"before_pt": a, "after_pt": b, "spans": n} for (a, b), n in sorted(widths.items())
            ],
            "glyphs_in_changed_stroke_spans": affected_glyphs,
            "changed_pixels_outside_changed_stroke_spans": mask.histogram()[255],
        }


def micro_sample() -> bytes:
    """用 Helvetica 28 pt、0.3 pt 描边和填充绘制一个全合成短词。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=120)
        page.insert_text(
            (25, 65), "XXX", fontname="helv", fontsize=28, render_mode=2, border_width=0.3 / 28
        )
        return doc.tobytes()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="append", nargs=2, metavar=("PDF", "PAGE"), default=[])
    parser.add_argument("--box", type=float, nargs=4, default=[1, 1, 6, 6])
    parser.add_argument("--native", action="store_true", help="对照原生 MuPDF 涂销行为")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output is None:
        name = "blank-control-native.json" if args.native else "blank-control.json"
        args.output = Path("reports/stroke-fix") / name
    if args.output.suffix.lower() != ".json":
        parser.error("输出文件须使用 .json 后缀")
    box = pymupdf.Rect(args.box)
    cases = [
        control(
            micro_sample(), "builtin-helvetica", 1, pymupdf.Rect(1, 1, 6, 6), native=args.native
        )
    ]
    for item, number in args.sample:
        path = Path(item)
        cases.append(control(path.read_bytes(), path.stem, int(number), box, native=args.native))
    result = {
        "pymupdf": pymupdf.VersionBind,
        "mupdf": pymupdf.VersionFitz,
        "dpi": DPI,
        "redaction": "native" if args.native else "preserve-strokes",
        "channel_delta_above": CHANNEL_TOLERANCE,
        "cases": cases,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.basicConfig(level=logging.INFO)
    logging.info("已保存 %d 组对照指标到 %s", len(cases), args.output)


if __name__ == "__main__":
    main()
