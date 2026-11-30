"""阶段 0.4：对选中的一次图片做移动、缩放、删除或替换。

每个案例从原始 PDF 字节打开独立副本。撤销和重做在序列化之前完成；
保存使用另一份内存副本，避免在开启 journal 的工作文档上先调用 ``tobytes()``。
替换图按拉伸放入原边界，不改为适应或填充。
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pikepdf
import pymupdf
from PIL import Image
from spikes.image_content import (
    Appearance,
    StreamPlan,
    StreamRefusal,
    add_rgb_image,
    bind_xobjects,
    commit_stream,
    inspect_appearances,
    plan_edit,
)
from spikes.image_report import (
    expand_rect,
    hidden_ring_pixels,
    mean_color,
    measure,
    pixel_box,
    save_views,
)
from spikes.trial_geometry import (
    Matrix6,
    Rect,
    intersect_rects,
    map_rect,
    placed_image_matrix,
    placement_bbox,
    scale_about,
    translation,
    user_to_pdf,
)
from spikes.trial_integrity import IntegrityFailure, check_saved_copy

logger = logging.getLogger(__name__)

MOVE = translation(60, 40)
SCALE = 0.5
ASPECT_MODE = "拉伸"
ASPECT_NOTE = (
    "宽高比按拉伸处理：替换图是 16×8 像素的黄紫棋盘，像素宽高比 2:1，"
    "不按适应或填充改变放置矩形。内容流保留该次出现的原 cm，预期边界等于替换前的 bbox。"
)
OPERATIONS = ("move", "scale", "delete", "replace")
OP_LABELS = {"move": "移动", "scale": "缩放", "delete": "删除", "replace": "替换"}
_TEXT_OPS = {"Tj", "TJ", "'", '"'}


@dataclass(frozen=True)
class TrialSpec:
    """一次图片试验。页码和出现序号都从 0 计。"""

    file_name: str
    page_index: int
    occurrence: int
    operation: str
    group: str


def replacement_png() -> bytes:
    """返回与语料实色图明显不同的 16×8 棋盘。"""
    image = Image.new("RGB", (16, 8))
    pixels = []
    for y in range(image.height):
        for x in range(image.width):
            pixels.append((255, 220, 0) if (x // 2 + y) % 2 == 0 else (180, 0, 255))
    image.putdata(pixels)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def build_repeated_image() -> bytes:
    """同一页用同一个资源名把同一张图片画两次。"""
    document = pymupdf.open()
    document.new_page()
    document[0].insert_image(
        pymupdf.Rect(36, 48, 156, 132),
        stream=_solid_png((0, 90, 220)),
        alpha=0,
        keep_proportion=False,
    )
    first = inspect_appearances(document[0])[0]
    if first.name is None:
        raise RuntimeError("重复图片夹具没有资源名")
    shifted = first.ctm @ translation(180, 0)
    extra = f"q\n{_matrix_text(shifted)} cm\n/{first.name} Do\nQ\n".encode()
    _replace_contents(document, 0, document[0].read_contents() + b"\n" + extra)
    document[0].insert_text((36, 28), "NEIGHBOR", fontname="helv", fontsize=12)
    shape = document[0].new_shape()
    shape.draw_line(pymupdf.Point(20, 320), pymupdf.Point(200, 320))
    shape.finish(color=(0, 0, 0), width=1.5)
    shape.commit()
    data = document.tobytes()
    document.close()
    return data


def build_curved_clip() -> bytes:
    """专属裁剪使用曲线，试验应拒绝并保持原文件。"""
    document = pymupdf.open()
    document.new_page()
    document[0].insert_image(
        pymupdf.Rect(80, 80, 220, 220),
        stream=_solid_png((255, 0, 0)),
        alpha=0,
        keep_proportion=False,
    )
    source = document[0].read_contents()
    curve = b"80 600 m\n120 680 180 680 220 600 c\n220 500 l\nh\nW\nn\n"
    if b"q\n" not in source:
        raise RuntimeError("曲线裁剪夹具没有找到图片块")
    _replace_contents(document, 0, source.replace(b"q\n", b"q\n" + curve, 1))
    data = document.tobytes()
    document.close()
    return data


def run_case(
    data: bytes,
    spec: TrialSpec,
    image_dir: Path | None = None,
    save_dir: Path | None = None,
) -> dict[str, Any]:
    """执行一次试验并返回可写入 JSON 的结果。"""
    document = pymupdf.open(stream=data, filetype="pdf")
    try:
        document.journal_enable()
        return _run_open(document, spec, image_dir, save_dir)
    except Exception as exc:
        logger.exception("图片试验 %s %s 中断", spec.file_name, spec.operation)
        return _row(spec, "fail", f"试验中断：{type(exc).__name__}: {exc}", save_reopen="未保存")
    finally:
        document.close()


def _run_open(
    document: pymupdf.Document,
    spec: TrialSpec,
    image_dir: Path | None,
    save_dir: Path | None,
) -> dict[str, Any]:
    page_no = spec.page_index
    before_contents = [document[index].read_contents() for index in range(document.page_count)]
    before_resources = [
        document.xref_get_key(document[index].xref, "Resources")
        for index in range(document.page_count)
    ]
    before_streams = [tuple(document[index].get_contents()) for index in range(document.page_count)]
    before_text = [_text_signature(document[index]) for index in range(document.page_count)]
    before_drawings = [_drawing_signature(document[index]) for index in range(document.page_count)]
    before_images = [_placements(document[index]) for index in range(document.page_count)]
    before_pixels = [_render(document[index]) for index in range(document.page_count)]
    page = document[page_no]
    try:
        appearances = inspect_appearances(page)
        _match_image_info(page, appearances, before_images[page_no])
        if spec.operation == "replace" and before_images[page_no][spec.occurrence]["has-mask"]:
            raise StreamRefusal("图片带有遮罩，替换会丢失遮罩")
        target = appearances[spec.occurrence]
        user = _user_matrix(spec.operation, target.display_bbox(page))
        plan = plan_edit(page, spec.occurrence, spec.operation, user)
    except StreamRefusal as exc:
        if document[page_no].read_contents() != before_contents[page_no]:
            return _row(spec, "fail", f"{exc.reason}；拒绝后内容流已改变", save_reopen="未保存")
        if document.journal_can_do().get("undo"):
            return _row(spec, "fail", f"{exc.reason}；拒绝后仍可以撤销", save_reopen="未保存")
        return _refused(spec, exc.reason, page, before_pixels[page_no][0], image_dir)

    _commit(document, page_no, plan, spec.operation)
    reasons: list[str] = []
    edited = document[page_no]
    after_pixels, after_raw = _render(edited)
    after_info = edited.get_image_info(xrefs=True)
    expected_bbox, expected_transform = _expected_placement(edited, target, spec.operation, user)
    actual_bbox, actual_transform = _actual_placement(after_info, spec)
    if spec.operation == "delete":
        if len(after_info) != len(before_images[page_no]) - 1:
            reasons.append("删除后的图片出现次数不对")
    elif actual_bbox is None or expected_bbox is None or not _near(actual_bbox, expected_bbox):
        reasons.append("实际 bbox 与预期不一致")
    elif (
        actual_transform is None
        or expected_transform is None
        or not _near(actual_transform, expected_transform)
    ):
        reasons.append("实际变换与预期不一致")
    if _text_signature(edited) != before_text[page_no]:
        reasons.append("本页文字或坐标发生变化")
    if _drawing_signature(edited) != before_drawings[page_no]:
        reasons.append("本页矢量图形发生变化")
    if not _others_kept(before_images[page_no], after_info, spec):
        reasons.append("同页其他图片的位置或像素摘要发生变化")
    for index in range(document.page_count):
        if index == page_no:
            continue
        other = document[index]
        _other_image, other_raw = _render(other)
        if other_raw != before_pixels[index][1]:
            reasons.append(f"第 {index + 1} 页像素发生变化")
        if _text_signature(other) != before_text[index]:
            reasons.append(f"第 {index + 1} 页文字发生变化")
        if tuple(other.get_contents()) != before_streams[index]:
            reasons.append(f"第 {index + 1} 页内容流对象被替换")
        if document.xref_get_key(other.xref, "Resources") != before_resources[index]:
            reasons.append(f"第 {index + 1} 页资源字典发生变化")
    if (
        spec.operation in {"move", "scale"}
        and document.xref_get_key(edited.xref, "Resources") != before_resources[page_no]
    ):
        reasons.append("移动或缩放改写了资源字典")
    old_visible = _visible(target, page, None)
    new_visible = None if spec.operation == "delete" else _visible(target, page, user)
    metrics = measure(edited, before_pixels[page_no][0], after_pixels, old_visible, new_visible)
    if not metrics["ok"]:
        reasons.append(str(metrics["reason"]))
    leak = _leak(edited, after_pixels, target, spec.operation, user, expected_bbox)
    if leak not in (None, 0):
        reasons.append("裁剪范围之外出现了本应被遮住的图像")
    _check_content(edited, target, plan, spec, before_contents[page_no], reasons)
    _check_colors(
        edited,
        before_pixels[page_no][0],
        after_pixels,
        before_text[page_no],
        old_visible,
        new_visible,
        spec,
        reasons,
    )
    edited_snapshot = after_raw
    edited_info = [_placement_key(item) for item in after_info]
    if not _undo_redo(
        document,
        page_no,
        before_contents[page_no],
        before_pixels[page_no][1],
        edited_snapshot,
        edited_info,
    ):
        reasons.append("撤销或重做没有恢复对应状态")
        save_result = "未保存"
    elif save_dir is None:
        save_result = "未执行"
    else:
        save_result = _save(document, page_no, save_dir)
        if not save_result.startswith("fonttools") and not save_result.startswith("native"):
            reasons.append(save_result)
    images: list[str] = []
    if image_dir is not None and "mask" in metrics and "box" in metrics:
        images = save_views(
            before_pixels[page_no][0],
            after_pixels,
            metrics["mask"],
            metrics["box"],
            image_dir,
            f"{spec.group}-{spec.file_name}-{spec.page_index}-{spec.occurrence}-{spec.operation}",
        )
    notes = ASPECT_NOTE if spec.operation == "replace" else _inline_note(target, spec.operation)
    if target.kind == "inline" and spec.operation == "replace":
        notes = "替换时不保留 BI/ID/EI，改为新建 Image XObject。" + ASPECT_NOTE
    return _row(
        spec,
        "pass" if not reasons else "fail",
        "；".join(reasons),
        expected_bbox=expected_bbox,
        actual_bbox=actual_bbox,
        expected_transform=expected_transform,
        actual_transform=actual_transform,
        outside_changed=metrics.get("outside_changed"),
        outside_pixels=metrics.get("outside_pixels"),
        outside_ratio=metrics.get("outside_ratio"),
        inside_changed=metrics.get("inside_changed"),
        clip_leak_pixels=leak,
        save_reopen=save_result,
        images=images,
        notes=notes,
        text_unchanged=_text_signature(document[page_no]) == before_text[page_no],
        other_pages_identical=not any("页像素" in item or "页文字" in item for item in reasons),
    )


def apply_recorded_edit(
    document: pymupdf.Document,
    page_index: int,
    occurrence: int,
    operation: str,
) -> Rect:
    """在已开启 journal 的文档上改写一次图片，并留下一个撤销步骤。"""
    if not document.journal_is_enabled():
        raise RuntimeError("图片编辑需要已经开启的 journal")
    page = document[page_index]
    appearance = inspect_appearances(page)[occurrence]
    user = _user_matrix(operation, appearance.display_bbox(page))
    start = document.journal_position()[0]
    plan = plan_edit(page, occurrence, operation, user)
    _commit(document, page_index, plan, operation)
    if document.journal_position()[0] != start + 1:
        raise RuntimeError("图片编辑没有形成单独的撤销步骤")
    return appearance.display_bbox(page)


def _commit(document: pymupdf.Document, page_no: int, plan: StreamPlan, operation: str) -> None:
    document.journal_start_op(OP_LABELS[operation])
    try:
        additions: dict[str, int] = {}
        if plan.new_name is not None:
            additions[plan.new_name] = add_rgb_image(document, replacement_png())
        if additions or plan.drop_names:
            bind_xobjects(document[page_no], additions, set(plan.drop_names))
        commit_stream(document[page_no], plan.data)
    except Exception:
        document.journal_stop_op()
        document.journal_undo()
        raise
    document.journal_stop_op()


def _undo_redo(
    document: pymupdf.Document,
    page_no: int,
    original: bytes,
    before: bytes,
    edited: bytes,
    edited_info: list[tuple],
) -> bool:
    document.journal_undo()
    restored = document[page_no]
    undone = restored.read_contents() == original and _render(restored)[1] == before
    document.journal_redo()
    redone = document[page_no]
    return (
        undone
        and _render(redone)[1] == edited
        and [_placement_key(item) for item in redone.get_image_info(xrefs=True)] == edited_info
    )


def _save(document: pymupdf.Document, page_no: int, save_dir: Path) -> str:
    try:
        return check_saved_copy(document, page_no, save_dir)
    except IntegrityFailure as exc:
        return exc.reason


def _refused(
    spec: TrialSpec,
    reason: str,
    page: pymupdf.Page,
    before: Image.Image,
    image_dir: Path | None,
) -> dict[str, Any]:
    images: list[str] = []
    if image_dir is not None:
        box = pixel_box(page, expand_rect((72, 72, 220, 220), 2), before.size)
        if box is not None:
            images = save_views(
                before,
                before,
                Image.new("L", before.size, 0),
                box,
                image_dir,
                f"refused-{spec.file_name}-{spec.operation}",
            )
    return _row(
        spec,
        "refused",
        reason,
        outside_changed=0,
        outside_pixels=before.width * before.height,
        outside_ratio=0.0,
        inside_changed=0,
        clip_leak_pixels=None,
        save_reopen="未保存",
        images=images,
        notes="未修改文档",
        text_unchanged=True,
        other_pages_identical=True,
    )


def _check_content(
    page: pymupdf.Page,
    target: Appearance,
    plan: StreamPlan,
    spec: TrialSpec,
    original: bytes,
    reasons: list[str],
) -> None:
    updated = page.read_contents()
    if (
        target.inline_marker
        and spec.operation in {"delete", "replace"}
        and target.inline_marker in updated
    ):
        reasons.append("选中的旧内联图仍留在内容流中")
    if (
        target.kind == "inline"
        and spec.operation in {"move", "scale"}
        and target.inline_marker not in updated
    ):
        reasons.append("移动或缩放后内联图样本丢失")
    if spec.operation == "replace":
        found = inspect_appearances(page)
        chosen = found[spec.occurrence]
        if chosen.kind != "xobject" or chosen.name != plan.new_name:
            reasons.append("替换后选中的绘制指令没有指向新图片")
        elif not _pattern_written(page.parent, chosen.xref):
            reasons.append("新图片对象里没有黄紫棋盘")
    order_before = _image_precedes_text(original)
    if order_before is True and _image_precedes_text(updated) is not True:
        reasons.append("文字不再绘制于图片之后")


def _check_colors(
    page: pymupdf.Page,
    before: Image.Image,
    after: Image.Image,
    text: tuple,
    old_visible: Rect | None,
    new_visible: Rect | None,
    spec: TrialSpec,
    reasons: list[str],
) -> None:
    if spec.operation in {"move", "scale"} and old_visible and new_visible:
        if not _text_hits(text, _center(old_visible)) and not _text_hits(
            text, _center(new_visible)
        ):
            old_color = mean_color(page, before, old_visible)
            new_color = mean_color(page, after, new_visible)
            if (
                old_color
                and new_color
                and any(abs(a - b) > 8 for a, b in zip(old_color, new_color, strict=True))
            ):
                reasons.append("移动或缩放后图片中心颜色发生变化")
    if spec.operation == "replace" and old_visible:
        if not _ink_remains(page, before, after, text, old_visible):
            reasons.append("替换后原来盖住图片的文字不再位于图片之上")


def _ink_remains(
    page: pymupdf.Page,
    before: Image.Image,
    after: Image.Image,
    text: tuple,
    image_bbox: Rect,
) -> bool:
    for _char, _origin, bbox in text:
        if not _contains(image_bbox, _center(bbox)):
            continue
        box = pixel_box(page, bbox, before.size)
        if box is None:
            continue
        point = _darkest(before, box)
        if point is None or point[2] > 200:
            continue
        pixel = after.getpixel((point[0], point[1]))
        if sum(pixel[:3]) > 200:
            return False
    return True


def _leak(
    page: pymupdf.Page,
    image: Image.Image,
    target: Appearance,
    operation: str,
    user: Matrix6 | None,
    image_bbox: Rect | None,
) -> int | None:
    if operation == "delete" or image_bbox is None:
        return None
    clip = _clip_bounds(target, page, user if operation in {"move", "scale"} else None)
    if clip is None:
        return None
    return hidden_ring_pixels(page, image, image_bbox, clip)


def _visible(target: Appearance, page: pymupdf.Page, user: Matrix6 | None) -> Rect | None:
    image = target.display_bbox(page) if user is None else map_rect(target.display_bbox(page), user)
    clip = _clip_bounds(target, page, user)
    if clip is None:
        return image
    return intersect_rects([image, clip])


def _clip_bounds(target: Appearance, page: pymupdf.Page, user: Matrix6 | None) -> Rect | None:
    moving = target.display_clips(page, moving=True)
    if user is not None:
        moving = [map_rect(rect, user) for rect in moving]
    clips = moving + target.display_clips(page, moving=False)
    if not clips:
        return None
    return intersect_rects(clips)


def _expected_placement(
    page: pymupdf.Page,
    target: Appearance,
    operation: str,
    user: Matrix6 | None,
) -> tuple[Rect | None, tuple[float, ...] | None]:
    if operation == "delete":
        return None, None
    ctm = target.ctm if user is None else target.ctm @ user_to_pdf(page, user)
    return placement_bbox(ctm, page), placed_image_matrix(ctm, page).as_tuple()


def _actual_placement(
    infos: list[dict[str, Any]], spec: TrialSpec
) -> tuple[tuple[float, ...] | None, tuple[float, ...] | None]:
    if spec.operation == "delete" or spec.occurrence >= len(infos):
        return None, None
    item = infos[spec.occurrence]
    return tuple(item["bbox"]), tuple(item["transform"])


def _others_kept(
    before: list[dict[str, Any]], after: list[dict[str, Any]], spec: TrialSpec
) -> bool:
    if spec.operation == "delete":
        expected = [item for index, item in enumerate(before) if index != spec.occurrence]
        actual = after
    else:
        expected = [item for index, item in enumerate(before) if index != spec.occurrence]
        actual = [item for index, item in enumerate(after) if index != spec.occurrence]
    if len(expected) != len(actual):
        return False
    return all(
        _placement_key(old) == _placement_key(new)
        for old, new in zip(expected, actual, strict=True)
    )


def _match_image_info(
    page: pymupdf.Page, appearances: list[Appearance], infos: list[dict[str, Any]]
) -> None:
    if len(appearances) != len(infos):
        raise StreamRefusal("图片出现次数与 get_image_info() 不一致，无法确认目标")
    for appearance, info in zip(appearances, infos, strict=True):
        if not _near(appearance.display_bbox(page), info["bbox"]):
            raise StreamRefusal("解析得到的边界与 get_image_info() 不一致")
        predicted = placed_image_matrix(appearance.ctm, page).as_tuple()
        if not _near(predicted, info["transform"]):
            raise StreamRefusal("解析得到的变换与 get_image_info() 不一致")
        if int(info["xref"]) != appearance.xref:
            raise StreamRefusal("解析得到的 xref 与 get_image_info() 不一致")


def _user_matrix(operation: str, bbox: Rect) -> Matrix6 | None:
    if operation == "move":
        return MOVE
    if operation == "scale":
        return scale_about(SCALE, SCALE, (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    return None


def _pattern_written(document: pymupdf.Document, xref: int) -> bool:
    if xref <= 0:
        return False
    pixmap = pymupdf.Pixmap(document, xref)
    if pixmap.n < 3:
        return False
    yellow = purple = False
    step = pixmap.n
    samples = pixmap.samples
    for offset in range(0, len(samples), step):
        red, green, blue = samples[offset], samples[offset + 1], samples[offset + 2]
        yellow = yellow or (red > 230 and green > 180 and blue < 40)
        purple = purple or (red > 140 and green < 40 and blue > 220)
        if yellow and purple:
            return True
    return False


def _image_precedes_text(data: bytes) -> bool | None:
    with pikepdf.Pdf.new() as scratch:
        instructions = pikepdf.parse_content_stream(pikepdf.Stream(scratch, data))
        image_at = None
        text_at = None
        for index, instruction in enumerate(instructions):
            operator = str(instruction.operator)
            if image_at is None and operator in {"Do", "INLINE IMAGE"}:
                image_at = index
            if text_at is None and operator in _TEXT_OPS:
                text_at = index
        if text_at is None:
            return None
        if image_at is None:
            return True
        return image_at < text_at


def _text_signature(page: pymupdf.Page) -> tuple:
    display = page.get_displaylist(annots=False)
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    extracted = pymupdf.TextPage(display.get_textpage(flags=flags)).extractRAWDICT()
    chars = []
    for block in extracted["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    chars.append(
                        (
                            char["c"],
                            tuple(round(float(value), 3) for value in char["origin"]),
                            tuple(round(float(value), 3) for value in char["bbox"]),
                        )
                    )
    return tuple(chars)


def _drawing_signature(page: pymupdf.Page) -> tuple:
    rows = []
    for item in page.get_drawings():
        rows.append(
            (
                item["type"],
                tuple(round(float(value), 2) for value in item["rect"]),
                round(float(item.get("width") or 0), 2),
            )
        )
    return tuple(rows)


def _placements(page: pymupdf.Page) -> list[dict[str, Any]]:
    page._image_info = None
    return page.get_image_info(xrefs=True)


def _render(page: pymupdf.Page) -> tuple[Image.Image, bytes]:
    pixmap = page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False)
    raw = bytes(pixmap.samples_mv)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), raw), raw


def _placement_key(info: dict[str, Any]) -> tuple:
    digest = info.get("digest")
    return (
        tuple(round(float(value), 3) for value in info["bbox"]),
        tuple(round(float(value), 3) for value in info["transform"]),
        int(info["xref"]),
        bytes(digest) if digest else b"",
    )


def _darkest(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[int, int, int] | None:
    crop = image.crop(box)
    darkest = None
    for y in range(crop.height):
        for x in range(crop.width):
            pixel = crop.getpixel((x, y))
            total = int(pixel[0]) + int(pixel[1]) + int(pixel[2])
            if darkest is None or total < darkest[2]:
                darkest = (box[0] + x, box[1] + y, total)
    return darkest


def _center(rect: Rect) -> tuple[float, float]:
    return ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)


def _contains(rect: Rect, point: tuple[float, float]) -> bool:
    return rect[0] <= point[0] <= rect[2] and rect[1] <= point[1] <= rect[3]


def _text_hits(text: tuple, point: tuple[float, float]) -> bool:
    return any(_contains(bbox, point) for _char, _origin, bbox in text)


def _near(actual: object, expected: object, tolerance: float = 0.05) -> bool:
    left = tuple(actual)  # type: ignore[arg-type]
    right = tuple(expected)  # type: ignore[arg-type]
    return len(left) == len(right) and all(
        abs(float(a) - float(b)) <= tolerance for a, b in zip(left, right, strict=True)
    )


def _inline_note(target: Appearance, operation: str) -> str:
    if target.kind == "inline" and operation in {"move", "scale"}:
        return "移动和缩放仍保留 BI/ID/EI，不转成 Image XObject。"
    if target.kind == "inline" and operation == "delete":
        return "删除的是内容流中的 BI/ID/EI，没有另加遮盖。"
    if target.dedicated_clip and operation in {"move", "scale"}:
        return "裁剪路径与图片位于同一个 q…Q，变换作用于整段。"
    return ""


def _row(spec: TrialSpec, status: str, reason: str, **fields: Any) -> dict[str, Any]:
    row = {
        "file": spec.file_name,
        "page": spec.page_index + 1,
        "occurrence": spec.occurrence,
        "operation": OP_LABELS.get(spec.operation, spec.operation),
        "operation_id": spec.operation,
        "group": spec.group,
        "status": status,
        "reason": reason,
        "expected_bbox": _json_numbers(fields.get("expected_bbox")),
        "actual_bbox": _json_numbers(fields.get("actual_bbox")),
        "expected_transform": _json_numbers(fields.get("expected_transform")),
        "actual_transform": _json_numbers(fields.get("actual_transform")),
        "outside_changed": fields.get("outside_changed"),
        "outside_pixels": fields.get("outside_pixels"),
        "outside_ratio": fields.get("outside_ratio"),
        "inside_changed": fields.get("inside_changed"),
        "clip_leak_pixels": fields.get("clip_leak_pixels"),
        "save_reopen": fields.get("save_reopen", "未保存"),
        "images": fields.get("images") or [],
        "notes": fields.get("notes") or "",
        "text_unchanged": fields.get("text_unchanged"),
        "other_pages_identical": fields.get("other_pages_identical"),
        "aspect_ratio": ASPECT_MODE if spec.operation == "replace" and status != "refused" else "",
    }
    return row


def _json_numbers(value: object) -> list[float] | None:
    if value is None:
        return None
    return [round(float(item), 4) for item in value]  # type: ignore[arg-type]


def _solid_png(color: tuple[int, int, int], size: int = 8) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size), 0)
    pixmap.set_rect(pixmap.irect, color)
    return pixmap.tobytes("png")


def _matrix_text(matrix: Matrix6) -> str:
    return " ".join(f"{float(value):.4f}" for value in matrix)


def _replace_contents(document: pymupdf.Document, page_index: int, data: bytes) -> None:
    xref = document.get_new_xref()
    document.update_object(xref, "<<>>")
    document.update_stream(xref, data)
    document[page_index].set_contents(xref)
