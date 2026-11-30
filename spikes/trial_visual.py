"""阶段 0.2/0.3 的页面像素度量和本地静态报告。"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageChops, ImageOps

DPI = 144
CHANNEL_TOLERANCE = 8
SAME_INK_LIMIT = 0.05
OUTSIDE_LIMIT = 0.001
MODE_LABELS = {"same": "同文回写", "short": "短句", "long": "长句", "mixed": "中英混排"}
STATUS_LABELS = {"pass": "通过", "fail": "失败", "readonly": "只读"}
GROUP_LABELS = {"synthetic": "合成样本", "common": "常见横排文档", "other": "其他真实文档"}
PIXEL_MASK = [0 if value <= CHANNEL_TOLERANCE else 255 for value in range(256)]


def render_baseline(page: pymupdf.Page) -> Image.Image:
    """取得可在同一页多个独立试验间复用的原页 RGB 快照。"""
    pixmap = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples_mv)


def neighbor_strokes_changed(
    before_page: pymupdf.Page,
    after_page: pymupdf.Page,
    target_origins: set[tuple[float, float]],
) -> int:
    """比较目标字形原点之外的描边。描边加粗、消失或新增按不同字形计数。"""
    excluded = {(round(x, 3), round(y, 3)) for x, y in target_origins}

    def widths(page: pymupdf.Page) -> dict[tuple[int, float, float], Counter[float]]:
        # 2.1 的 get_texttrace 在旋转页临时修改 /Rotate。独立副本隔离这一读取副作用。
        if page.rotation and page.parent.journal_is_enabled():
            with pymupdf.open(stream=page.parent.tobytes(), filetype="pdf") as snapshot:
                return widths(snapshot[page.number])
        groups: dict[tuple[int, float, float], Counter[float]] = defaultdict(Counter)
        for span in page.get_texttrace():
            if span["type"] != 1:
                continue
            width = round(float(span["linewidth"]), 3)
            for codepoint, _gid, (x, y), _box in span["chars"]:
                origin = round(x, 3), round(y, 3)
                if origin not in excluded:
                    groups[codepoint, *origin][width] += 1
        return groups

    old, new = widths(before_page), widths(after_page)
    changed = 0
    for glyph in old.keys() | new.keys():
        old_widths, new_widths = old[glyph], new[glyph]
        changed += max((old_widths - new_widths).total(), (new_widths - old_widths).total())
    return changed


def _region(
    page: pymupdf.Page, bbox: pymupdf.Rect, size: tuple[int, int]
) -> tuple[int, int, int, int]:
    # rawdict 坐标相对于未旋转的可见页。rotation_matrix 同时处理旋转带来的平移。
    region = (bbox + (-2, -2, 2, 2)) * page.rotation_matrix
    region = (region & page.rect) * pymupdf.Matrix(DPI / 72, DPI / 72)
    return tuple(region.irect & pymupdf.IRect(0, 0, *size))


def _max_channel(image: Image.Image) -> Image.Image:
    red, green, blue = image.split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def _edges(image: Image.Image) -> Image.Image:
    """标记与上方或左方一像素颜色相差超过容差的位置。"""
    mask = Image.new("L", image.size)
    if image.width > 1:
        left = image.crop((0, 0, image.width - 1, image.height))
        right = image.crop((1, 0, image.width, image.height))
        mask.paste(_max_channel(ImageChops.difference(left, right)), (1, 0))
    if image.height > 1:
        above = image.crop((0, 0, image.width, image.height - 1))
        below = image.crop((0, 1, image.width, image.height))
        dy = _max_channel(ImageChops.difference(above, below))
        mask.paste(ImageChops.lighter(mask.crop((0, 1, *mask.size)), dy), (0, 1))
    return mask.point(PIXEL_MASK)


def _ink_count(before: Image.Image, after: Image.Image) -> tuple[int, str]:
    # 用实际底色估算前景，避免大块白底或色底图片把一整字的变化稀释。
    grid = before.resize((min(96, before.width), min(96, before.height)), Image.Resampling.NEAREST)
    colors = grid.getcolors(maxcolors=grid.width * grid.height)
    count, background = max(colors)
    if count * 2 >= grid.width * grid.height:
        background_image = Image.new("RGB", before.size, background)
        old = _max_channel(ImageChops.difference(before, background_image))
        new = _max_channel(ImageChops.difference(after, background_image))
        ink = ImageChops.lighter(old, new).point(PIXEL_MASK)
        method = "单色底前景"
    else:
        ink = ImageChops.lighter(_edges(before), _edges(after))
        method = "复杂背景边缘估算"
    return ink.histogram()[255], method


def _save_images(
    before: Image.Image,
    after: Image.Image,
    mask: Image.Image,
    box: tuple[int, int, int, int],
    directory: Path,
    stem: str,
) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    # 区域外出现变化时也放进截图，便于定位受影响的邻近内容。
    rect = pymupdf.IRect(box) + (-24, -24, 24, 24)
    changed_bounds = mask.getbbox()
    if changed_bounds:
        rect |= pymupdf.IRect(changed_bounds) + (-8, -8, 8, 8)
    crop = tuple(rect & pymupdf.IRect(0, 0, *before.size))
    old = before.crop(crop)
    new = after.crop(crop)
    diff = ImageOps.colorize(ImageOps.grayscale(old), "#9b9fa6", "#fafafa")
    diff.paste("#cf154b", mask=mask.crop(crop))
    key = hashlib.sha256(stem.encode("utf-8")).hexdigest()[:24]
    paths = []
    for name, image in (("before", old), ("after", new), ("diff", diff)):
        path = directory / f"{key}-{name}.png"
        image.save(path, compress_level=2)
        paths.append(f"images/{path.name}")
    return paths


def compare(
    before_page: pymupdf.Page,
    after_page: pymupdf.Page,
    bbox: pymupdf.Rect | tuple[float, float, float, float],
    mode: str,
    image_dir: Path | None = None,
    stem: str = "trial",
    *,
    before_image: Image.Image | None = None,
) -> dict[str, Any]:
    """比较同一页独立试验前后；bbox 用未旋转的可见页面坐标，包含新旧文字。"""
    if mode not in MODE_LABELS:
        raise ValueError(f"未知试验模式 {mode}")
    if (
        before_page.rect != after_page.rect
        or before_page.cropbox != after_page.cropbox
        or before_page.rotation != after_page.rotation
    ):
        return {"ok": False, "reason": "页面框或旋转发生变化"}
    before = before_image if before_image is not None else render_baseline(before_page)
    after = render_baseline(after_page)
    box = _region(before_page, pymupdf.Rect(bbox), before.size)
    if pymupdf.IRect(box).is_empty:
        return {"ok": False, "reason": "编辑区域位于可见页面外"}
    mask = _max_channel(ImageChops.difference(before, after)).point(PIXEL_MASK)
    inside = mask.crop(box)
    inside_changed = inside.histogram()[255]
    outside_changed = mask.histogram()[255] - inside_changed
    ink_pixels, ink_method = _ink_count(before.crop(box), after.crop(box))
    outside_pixels = before.width * before.height - inside.width * inside.height
    inside_ratio = inside_changed / max(ink_pixels, 1)
    outside_ratio = outside_changed / max(outside_pixels, 1)
    reason = ""
    if outside_ratio >= OUTSIDE_LIMIT:
        reason = "编辑区域外像素差异超限"
    elif mode == "same" and inside_ratio > SAME_INK_LIMIT:
        reason = "同文回写墨迹差异超限"
    elif mode != "same" and inside_changed == 0:
        reason = "改字后区域内无可见变化"
    elif mode == "same" and ink_pixels == 0:
        reason = "同文区域无可测墨迹"
    result = {
        "ok": not reason,
        "reason": reason,
        "inside_changed": inside_changed,
        "ink_pixels": ink_pixels,
        "ink_method": ink_method,
        "outside_changed": outside_changed,
        "outside_pixels": outside_pixels,
        "inside_ratio": inside_ratio,
        "outside_ratio": outside_ratio,
        "outside_review": 0 < outside_ratio < OUTSIDE_LIMIT,
    }
    if image_dir is not None:
        result["images"] = _save_images(before, after, mask, box, image_dir, stem)
    return result


_STYLE = """
body{font:16px/1.55 system-ui,'Microsoft YaHei',sans-serif;color:#202a34;
background:#f4f5f3;margin:0}main{max-width:1180px;margin:auto;padding:2rem 1rem 5rem}
h1,h2{line-height:1.25}h2{margin-top:2rem}a{color:#125b80}
table{width:100%;border-collapse:collapse;background:white}td,th{padding:.45rem .65rem;
text-align:left;border-bottom:1px solid #d6dbdf}th{background:#e8edf0}
details{background:white;border:1px solid #dadfe3;border-radius:6px;padding:.6rem 1rem;
margin:.5rem 0}summary{cursor:pointer;overflow-wrap:anywhere}.images{display:flex;
gap:.65rem;flex-wrap:wrap}figure{margin:0;flex:1 1 210px;min-width:0}
img{max-width:100%;border:1px solid #d6dadd}figcaption{color:#465765}
strong{font-weight:650}.fail{color:#a61137}.readonly{color:#725419}.pass{color:#11623c}
td,dd{overflow-wrap:anywhere}.note{max-width:80ch}
"""


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style>"
        f"<main>{body}</main></html>"
    )


def _table(headers: list[str], escaped_rows: list[list[str]]) -> str:
    head = "".join(f"<th>{escape(item)}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in escaped_rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _percent(ratio: float | None) -> str:
    return f"{ratio:.3%}" if ratio is not None else "—"


def _case(row: dict[str, Any]) -> str:
    status = escape(str(row["status"]))
    mode = escape(MODE_LABELS.get(row["mode"], row["mode"]))
    location = f"第 {escape(str(row.get('page', '—')))} 页 · {escape(str(row.get('block', '—')))}"
    heading = (
        f'<strong class="{status}">{STATUS_LABELS.get(status, status)}</strong> · '
        f"{location} · {mode}　{escape(str(row.get('reason') or ''))}"
    )
    metrics = (
        f"<p>框内变化 {_percent(row.get('inside_ratio'))}，"
        f"{escape(str(row.get('ink_method') or '墨迹'))}计数 "
        f"{row.get('inside_changed', '—')} / {row.get('ink_pixels', '—')}。"
        f"框外变化 {_percent(row.get('outside_ratio'))}"
        f"（{row.get('outside_changed', '—')} / {row.get('outside_pixels', '—')} 像素）。</p>"
    )
    if row.get("font_source"):
        metrics += (
            f"<p>字体来源 {escape(str(row['font_source']))}。写入 {row.get('lines', '—')} 行。</p>"
        )
    if row.get("outside_review"):
        metrics += "<p>区外存在小于 0.1% 的像素差异，请复核原因。</p>"
    if row.get("neighbor_strokes_changed"):
        metrics += f"<p>受影响的非目标描边字形共 {row['neighbor_strokes_changed']} 个。</p>"
    images = ""
    for label, link in zip(("改前", "改后", "差异"), row.get("images", []), strict=False):
        href = escape(str(link), quote=True)
        images += (
            f'<figure><figcaption>{label}</figcaption><a href="{href}">'
            f'<img src="{href}" loading="lazy" alt="{label}"></a></figure>'
        )
    if images:
        metrics += f"<p>图像状态　{escape(str(row.get('image_state') or '试验副本'))}</p>"
    else:
        metrics += "<p>本条仅记录数值及原因。相同文件中的代表案例附有截图。</p>"
    return (
        f"<details><summary>{heading}</summary>{metrics}"
        f"<div class='images'>{images}</div></details>"
    )


def write_report(out_dir: Path, summary: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """写出本地 HTML 索引及逐文件试验明细，分母包括失败和只读段落。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    matrix: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    reviews: Counter[tuple[str, str]] = Counter()
    by_file: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    reasons: Counter[tuple[str, str, str]] = Counter()
    for row in rows:
        group, mode = str(row["group"]), str(row["mode"])
        matrix[group, mode][row["status"]] += 1
        if row.get("outside_review"):
            reviews[group, mode] += 1
        by_file[group, str(row["file_id"])].append(row)
        if row["status"] != "pass":
            reasons[group, mode, str(row.get("reason") or "未归类")] += 1
    matrix_rows = []
    for (group, mode), counts in sorted(matrix.items()):
        total = counts.total()
        matrix_rows.append(
            [
                escape(GROUP_LABELS.get(group, group)),
                escape(MODE_LABELS.get(mode, mode)),
                str(total),
                str(counts["pass"]),
                str(counts["fail"]),
                str(counts["readonly"]),
                _percent(counts["pass"] / total),
                str(reviews[group, mode]),
            ]
        )
    file_rows = []
    for (group, file_id), cases in sorted(by_file.items()):
        digest = hashlib.sha256(f"{group}/{file_id}".encode()).hexdigest()[:20]
        filename = f"file-{digest}.html"
        group_label = GROUP_LABELS.get(group, group)
        title = f"{group_label} · {file_id}"
        details = "".join(_case(row) for row in cases)
        body = f'<a href="index.html">返回试验总表</a><h1>{escape(title)}</h1>{details}'
        (out_dir / filename).write_text(_page(title, body), encoding="utf-8")
        counts = Counter(row["status"] for row in cases)
        file_rows.append(
            [
                escape(group_label),
                f'<a href="{filename}">{escape(file_id)}</a>',
                str(len(cases)),
                str(counts["pass"]),
                str(counts["fail"]),
                str(counts["readonly"]),
            ]
        )
    tables = _table(
        ["样本组", "方式", "试验数", "通过", "失败", "只读", "通过率", "其中区外需复核"],
        matrix_rows,
    )
    tables += "<h2>失败及只读原因</h2>" + _table(
        ["样本组", "方式", "原因", "次数"],
        [
            [escape(GROUP_LABELS.get(g, g)), escape(MODE_LABELS.get(m, m)), escape(r), str(n)]
            for (g, m, r), n in reasons.most_common()
        ],
    )
    tables += "<h2>逐文件明细</h2>" + _table(
        ["样本组", "文件", "试验数", "通过", "失败", "只读"], file_rows
    )
    omitted = summary.get("skipped", [])
    if omitted:
        omissions: dict[tuple[str, str], list[str]] = defaultdict(list)
        for item in omitted:
            omissions[str(item["file_id"]), str(item["reason"])].append(
                str(item.get("page", "整份文件"))
            )
        tables += "<h2>未进入段落统计的文件和页面</h2>" + _table(
            ["文件", "原因", "页码"],
            [
                [escape(name), escape(reason), escape("、".join(pages))]
                for (name, reason), pages in sorted(omissions.items())
            ],
        )
    title = "0.2 同文回写与 0.3 改字试验"
    notes = summary.get("notes", [])
    if isinstance(notes, str):
        notes = [notes]
    notes_html = "".join(f'<p class="note">{escape(str(note))}</p>' for note in notes)
    body = (
        f"<h1>{title}</h1>{notes_html}<p class='note'>每行按一次段落试验统计，"
        "通过率包含只读和失败。"
        "页面以 144 dpi 渲染，任一 RGB 通道相差超过 8 级即计为变化。新旧文字框并集外扩 2 pt，"
        "方案要求框外变化占比小于 0.1%。低于门槛且存在差异的试验单列为“区外需复核”，"
        "可按文件查看像素数量。像素比较覆盖 CropBox 内的可见页面。"
        "同文回写的框内变化像素除以前后前景像素并集，须小于或等于 5%。"
        "从改前区域均匀取样最多 96×96 点。某种底色占样点至少一半时，"
        "任一通道与该颜色相差超过 8 级的像素算作前景。"
        "复杂底图使用与左邻或上邻相差超过 8 级的边缘像素估算，底图纹理也会计入。"
        "短句、长句及混排须出现可见变化。差异图以红色标记变化。</p>"
        f"<h2>试验结果</h2>{tables}"
    )
    (out_dir / "index.html").write_text(_page(title, body), encoding="utf-8")
