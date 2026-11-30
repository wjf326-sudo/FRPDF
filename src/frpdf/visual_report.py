"""Measure and display before/after page differences at a fixed resolution."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops, ImageDraw, ImageOps

from frpdf.core.geometry import Rect, edit_region_pixels

DPI = 144
CHANNEL_TOLERANCE = 8
OUTSIDE_LIMIT = 0.001


@dataclass(frozen=True, slots=True)
class VisualDiff:
    """Render evidence and changed-pixel counts outside the padded edit area."""

    before: Image.Image
    after: Image.Image
    difference: Image.Image
    edit_pixels: tuple[int, int, int, int] | None
    inside_changed: int
    outside_changed: int
    outside_pixels: int

    @property
    def outside_ratio(self) -> float:
        """Return the changed fraction outside the selected region."""
        return self.outside_changed / max(1, self.outside_pixels)

    @property
    def passed(self) -> bool:
        """Require fewer than 0.1 percent of pixels to change outside the edit."""
        return self.outside_ratio < OUTSIDE_LIMIT


def capture(page: pymupdf.Page) -> Image.Image:
    """Capture a full RGB page with annotations at 144 DPI."""
    pixmap = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples_mv)


def compare(
    before: Image.Image,
    after: Image.Image,
    page_rect: pymupdf.Rect,
    edit_bbox: Rect | None,
) -> VisualDiff:
    """Compare pixels over a fixed page, excluding the edit union and its 2 pt margin."""
    if before.mode != "RGB" or after.mode != "RGB" or before.size != after.size:
        raise ValueError("视觉回归需要相同尺寸的 RGB 页面")
    if before.width <= 0 or before.height <= 0:
        raise ValueError("视觉回归页面不能为空")
    area = None
    if edit_bbox is not None:
        rect = edit_region_pixels(edit_bbox, page_rect, DPI / 72)
        rect &= pymupdf.IRect(0, 0, before.width, before.height)
        if rect.is_empty:
            raise ValueError("编辑区域未覆盖页面")
        area = tuple(rect)
    red, green, blue = ImageChops.difference(before, after).split()
    largest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = largest.point([255 if value > CHANNEL_TOLERANCE else 0 for value in range(256)])
    difference = ImageOps.colorize(ImageOps.grayscale(before), "#bdc5c9", "#f9fbfb")
    difference.paste("#d52250", mask=mask)
    changed = mask.histogram()[255]
    total = before.width * before.height
    if area is None:
        return VisualDiff(before, after, difference, None, 0, changed, total)
    inside = mask.crop(area)
    inside_changed = inside.histogram()[255]
    ImageDraw.Draw(difference).rectangle(area, outline="#008299")
    return VisualDiff(
        before,
        after,
        difference,
        area,
        inside_changed,
        changed - inside_changed,
        total - inside.width * inside.height,
    )


def write_report(directory: Path, results: Sequence[tuple[str, VisualDiff]]) -> Path:
    """Write local before/after/difference images, metrics and an HTML index."""
    directory.mkdir(parents=True, exist_ok=True)
    images = directory / "images"
    images.mkdir(exist_ok=True)
    sections, metrics = [], []
    for index, (name, result) in enumerate(results, 1):
        figures = []
        for kind, label, image in (
            ("before", "编辑前", result.before),
            ("after", "编辑后", result.after),
            ("diff", "差异", result.difference),
        ):
            file = f"{index:03d}-{kind}.png"
            image.save(images / file, optimize=True)
            figures.append(
                f'<figure><a href="images/{file}"><img alt="{label}" src="images/{file}"></a>'
                f"<figcaption>{label}</figcaption></figure>"
            )
        status = "通过" if result.passed else "失败"
        css = "pass" if result.passed else "fail"
        sections.append(
            f"<section><h2>{escape(name)}</h2>"
            f'<p><strong class="{css}">{status}</strong> · '
            f"范围外变化 {result.outside_changed:,} / {result.outside_pixels:,}"
            f" 像素（{result.outside_ratio:.4%}），范围内变化 {result.inside_changed:,} 像素</p>"
            f'<div class="pages">{"".join(figures)}</div></section>'
        )
        metrics.append(
            {
                "name": name,
                "passed": result.passed,
                "edit_pixels": result.edit_pixels,
                "inside_changed": result.inside_changed,
                "outside_changed": result.outside_changed,
                "outside_pixels": result.outside_pixels,
                "outside_ratio": result.outside_ratio,
            }
        )
    (directory / "results.json").write_text(
        json.dumps(
            {
                "dpi": DPI,
                "tolerance": CHANNEL_TOLERANCE,
                "outside_limit": OUTSIDE_LIMIT,
                "cases": metrics,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>FRPDF 文字编辑视觉回归</title>"
        "<style>body{margin:0;color:#17232b;background:#f3f6f8;font:16px/1.6 system-ui,sans-serif}"
        "main{max-width:1220px;margin:auto;padding:24px}section{background:#fff;padding:20px;"
        "margin:20px 0;border:1px solid #d3dce3;border-radius:8px}.pages{display:grid;"
        "grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}figure{margin:0}"
        "img{width:100%;display:block;border:1px solid #d3dce3}.pass{color:#08724d}"
        ".fail{color:#b71d46}</style></head><body><main>"
        "<h1>FRPDF 文字编辑视觉回归</h1>"
        "<p>以 144 DPI 渲染。红色表示任一 RGB 通道变动大于 8，青线表示新旧文字区域外扩 2 pt。"
        "青线之外的像素变化率须小于 0.1%。</p>" + "".join(sections) + "</main></body></html>"
    )
    path = directory / "index.html"
    path.write_text(html, encoding="utf-8")
    return path
