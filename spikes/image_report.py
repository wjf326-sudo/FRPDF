"""阶段 0.4 的 144 dpi 像素度量和静态报告。"""

from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageChops, ImageOps
from spikes.trial_visual import CHANNEL_TOLERANCE, DPI, OUTSIDE_LIMIT, PIXEL_MASK, _max_channel

Rect = tuple[float, float, float, float]


def pixel_box(
    page: pymupdf.Page, rect: Rect, size: tuple[int, int]
) -> tuple[int, int, int, int] | None:
    """未旋转可见页坐标上的矩形对应到渲染图上的像素框。"""
    mapped = pymupdf.Rect(rect) * page.rotation_matrix
    mapped &= page.rect
    mapped *= pymupdf.Matrix(DPI / 72, DPI / 72)
    box = mapped.irect & pymupdf.IRect(0, 0, size[0], size[1])
    if box.is_empty or box.width <= 0 or box.height <= 0:
        return None
    return (box.x0, box.y0, box.x1, box.y1)


def expand_rect(rect: Rect, pad: float) -> Rect:
    """四边外扩，单位与 rect 相同。"""
    return (rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad)


def changed_mask(before: Image.Image, after: Image.Image) -> Image.Image:
    """任一通道差值大于 8 的像素为白。"""
    return _max_channel(ImageChops.difference(before, after)).point(PIXEL_MASK)


def measure(
    page: pymupdf.Page,
    before: Image.Image,
    after: Image.Image,
    old_visible: Rect | None,
    new_visible: Rect | None,
) -> dict[str, Any]:
    """比较可见区域并集外扩 2 pt 以内和以外的变化。"""
    regions = [rect for rect in (old_visible, new_visible) if rect is not None]
    if not regions:
        return {"ok": False, "reason": "没有可比较的可见区域"}
    union = (
        min(rect[0] for rect in regions),
        min(rect[1] for rect in regions),
        max(rect[2] for rect in regions),
        max(rect[3] for rect in regions),
    )
    box = pixel_box(page, expand_rect(union, 2), before.size)
    if box is None:
        return {"ok": False, "reason": "编辑区域位于可见页面外"}
    mask = changed_mask(before, after)
    inside = mask.crop(box).histogram()[255]
    outside = mask.histogram()[255] - inside
    outside_pixels = before.width * before.height - (box[2] - box[0]) * (box[3] - box[1])
    ratio = outside / max(outside_pixels, 1)
    reason = ""
    if ratio >= OUTSIDE_LIMIT:
        reason = "编辑区域外像素差异超限"
    elif inside == 0:
        reason = "目标区域没有出现预期变化"
    return {
        "ok": not reason,
        "reason": reason,
        "inside_changed": inside,
        "outside_changed": outside,
        "outside_pixels": outside_pixels,
        "outside_ratio": ratio,
        "box": box,
        "mask": mask,
    }


def hidden_ring_pixels(
    page: pymupdf.Page,
    image: Image.Image,
    image_bbox: Rect,
    clip_bbox: Rect,
) -> int:
    """统计图片框内、裁剪框外、且不是白色的像素。边界各让出 2 pt。"""
    outer = expand_rect(image_bbox, -2)
    inner = expand_rect(clip_bbox, 2)
    if outer[0] >= outer[2] or outer[1] >= outer[3]:
        return 0
    mask = Image.new("L", image.size, 0)
    outer_box = pixel_box(page, outer, image.size)
    if outer_box is None:
        return 0
    mask.paste(255, outer_box)
    inner_box = pixel_box(page, inner, image.size)
    if inner_box is not None:
        mask.paste(0, inner_box)
    white = Image.new("RGB", image.size, (255, 255, 255))
    ink = _max_channel(ImageChops.difference(image, white)).point(PIXEL_MASK)
    return ImageChops.multiply(ink, mask).histogram()[255]


def save_views(
    before: Image.Image,
    after: Image.Image,
    mask: Image.Image,
    box: tuple[int, int, int, int],
    directory: Path,
    stem: str,
) -> list[str]:
    """保存改前、改后和差异图，路径相对于报告目录。"""
    directory.mkdir(parents=True, exist_ok=True)
    rect = pymupdf.IRect(box) + (-24, -24, 24, 24)
    changed = mask.getbbox()
    if changed is not None:
        rect |= pymupdf.IRect(changed) + (-8, -8, 8, 8)
    crop = tuple(rect & pymupdf.IRect(0, 0, before.width, before.height))
    old = before.crop(crop)
    new = after.crop(crop)
    diff = ImageOps.colorize(ImageOps.grayscale(old), "#9b9fa6", "#fafafa")
    diff.paste("#cf154b", mask=mask.crop(crop))
    key = hashlib.sha256(stem.encode("utf-8")).hexdigest()[:24]
    paths = []
    for name, picture in (("before", old), ("after", new), ("diff", diff)):
        path = directory / f"{key}-{name}.png"
        picture.save(path, compress_level=2)
        paths.append(f"images/{path.name}")
    return paths


def mean_color(page: pymupdf.Page, image: Image.Image, rect: Rect) -> tuple[int, int, int] | None:
    """取矩形中心约 6 pt 见方的平均颜色。"""
    cx = (rect[0] + rect[2]) / 2
    cy = (rect[1] + rect[3]) / 2
    box = pixel_box(page, (cx - 3, cy - 3, cx + 3, cy + 3), image.size)
    if box is None:
        return None
    red, green, blue = image.crop(box).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    return int(red), int(green), int(blue)


def write_report(out_dir: Path, summary: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """写出 index.html。逐项数值在 results.json。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = "\n".join(_card(row) for row in rows)
    notes = "".join(f"<p>{escape(str(note))}</p>" for note in summary.get("notes", []))
    body = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>阶段 0.4 图片试验</title>
<style>
body {{ font: 16px/1.55 system-ui, "Microsoft YaHei", sans-serif; color: #202a34;
background: #f4f5f3; margin: 0; }}
main {{ max-width: 1180px; margin: auto; padding: 2rem 1rem 4rem; }}
table {{ width: 100%; border-collapse: collapse; background: white; }}
td, th {{ padding: .45rem .65rem; text-align: left; border-bottom: 1px solid #d6dbdf;
overflow-wrap: anywhere; }}
th {{ background: #e8edf0; }}
article {{ background: white; border: 1px solid #dadfe3; border-radius: 6px;
padding: .8rem 1rem; margin: .7rem 0; }}
.images {{ display: flex; gap: .65rem; flex-wrap: wrap; }}
figure {{ margin: 0; flex: 1 1 220px; }}
img {{ max-width: 100%; border: 1px solid #d6dadd; }}
.pass {{ color: #11623c; }} .fail {{ color: #a61137; }} .refused {{ color: #725419; }}
</style>
<main>
<h1>阶段 0.4 图片移动试验</h1>
{notes}
<p>操作通过 {summary["passed"]}，安全拒绝 {summary["refused"]}，失败 {summary["failed"]}。
页面按 144 dpi 渲染，任一 RGB 通道差值大于 {CHANNEL_TOLERANCE} 计为变化。
旧、新可见区域的并集外扩 2 pt，区外变化比例须小于 {OUTSIDE_LIMIT:.1%}。</p>
{cards}
</main></html>"""
    (out_dir / "index.html").write_text(body, encoding="utf-8")


def _card(row: dict[str, Any]) -> str:
    status = str(row["status"])
    label = {"pass": "通过", "fail": "失败", "refused": "安全拒绝"}.get(status, status)
    figures = ""
    for caption, link in zip(("改前", "改后", "差异"), row.get("images") or [], strict=False):
        href = escape(str(link), quote=True)
        figures += (
            f"<figure><figcaption>{caption}</figcaption>"
            f'<a href="{href}"><img src="{href}" alt="{caption}"></a></figure>'
        )
    leak = row.get("clip_leak_pixels")
    leak_text = "—" if leak is None else str(leak)
    ratio = row.get("outside_ratio")
    ratio_text = "—" if not isinstance(ratio, int | float) else f"{ratio:.4%}"
    return f"""<article>
<h2><span class="{escape(status)}">{label}</span>
{escape(str(row["file"]))} · 第 {row["page"]} 页 · {escape(str(row["operation"]))}</h2>
<p>{escape(str(row.get("reason") or "各项检查通过"))}</p>
<table><tbody>
<tr><th>预期 bbox</th><td>{escape(_fmt(row.get("expected_bbox")))}</td></tr>
<tr><th>实际 bbox</th><td>{escape(_fmt(row.get("actual_bbox")))}</td></tr>
<tr><th>区外变化像素</th><td>{row.get("outside_changed", "—")} / {row.get("outside_pixels", "—")}
（{ratio_text}）</td></tr>
<tr><th>目标区变化像素</th><td>{row.get("inside_changed", "—")}</td></tr>
<tr><th>裁剪外非白像素</th><td>{leak_text}</td></tr>
<tr><th>保存重开</th><td>{escape(str(row.get("save_reopen") or "—"))}</td></tr>
<tr><th>说明</th><td>{escape(str(row.get("notes") or ""))}</td></tr>
</tbody></table>
<div class="images">{figures}</div>
</article>"""


def _fmt(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        return ", ".join(f"{item:.2f}" if isinstance(item, float) else str(item) for item in value)
    return str(value)
