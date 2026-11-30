"""校验阶段 0.1 合成样本的结构。

这里的判断直接读 PDF 对象和内容流：内联图必须是 BI/ID/EI，
共享图片和共享 Form 必须是同一个对象号，裁剪和 CropBox 必须能在内容里对上。
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import pikepdf
import pymupdf

from fetch_fonts import default_font_dir
from make_corpus import (
    BODY_1,
    BODY_2,
    CROP_BOX,
    HEADER_ASCII,
    INLINE_HEIGHT,
    INLINE_SAMPLES,
    INLINE_WIDTH,
    INSIDE_MARKER,
    MEDIA_BOX,
    OUTSIDE_MARKER,
    OVERLAY_RECT,
    SAMPLE_BY_ID,
    SAMPLES,
    SHARED_RECTS,
    SUBSET_ABSENT,
    SUBSET_PRESENT,
    TABLE_CELLS,
    SampleSpec,
)

_HEX_TEXT = re.compile(rb"<([0-9A-Fa-f]+)>")


class CorpusVerificationError(Exception):
    """一份或多份样本没有满足预期特征。"""

    def __init__(self, problems: str | list[str]) -> None:
        items = [problems] if isinstance(problems, str) else problems
        self.problems = items
        super().__init__("\n".join(items))


def _numbers(value: object) -> tuple[float, ...]:
    if isinstance(value, str):
        return tuple(float(item) for item in re.findall(r"[-+0-9.]+", value))
    return tuple(float(item) for item in value)  # type: ignore[arg-type]


def _near(actual: tuple[float, ...], expected: tuple[float, ...], tolerance: float = 0.2) -> bool:
    return len(actual) == len(expected) and all(
        abs(left - right) <= tolerance for left, right in zip(actual, expected, strict=True)
    )


def _color_near(
    actual: tuple[int, ...], expected: tuple[int, int, int], tolerance: int = 8
) -> bool:
    return len(actual) >= 3 and all(
        abs(int(left) - right) <= tolerance
        for left, right in zip(actual[:3], expected, strict=True)
    )


def _contains_text(haystack: str, needle: str) -> bool:
    """比较提取文本。Noto 的 ToUnicode 会把部分字写成兼容区码位，NFKC 后与原文相同。"""
    return unicodedata.normalize("NFKC", needle) in unicodedata.normalize("NFKC", haystack)


def _compact_font(font_name: str) -> str:
    return font_name.replace(" ", "").replace("-", "")


def _spans(page: pymupdf.Page) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            found.extend(line["spans"])
    return found


def _span_with(page: pymupdf.Page, text: str) -> dict[str, object]:
    needle = unicodedata.normalize("NFKC", text)
    matches = [
        span for span in _spans(page) if needle in unicodedata.normalize("NFKC", str(span["text"]))
    ]
    if len(matches) != 1:
        raise CorpusVerificationError(
            f"文字 {text!r} 应出现在恰好一个 span 中，实际 {len(matches)} 个"
        )
    return matches[0]


def _point(value: object) -> tuple[float, float]:
    if hasattr(value, "x"):
        return float(value.x), float(value.y)  # type: ignore[attr-defined]
    sequence = value  # type: ignore[assignment]
    return float(sequence[0]), float(sequence[1])


def _check_visible_chinese(page: pymupdf.Page, problems: list[str]) -> None:
    """检查每个显式 Noto 汉字的黑色笔画，覆盖有色底图和页面旋转。"""
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if "Noto" not in span["font"]:
                    continue
                for char in span["chars"]:
                    if not re.fullmatch(r"[\u3400-\u9fff\uf900-\ufaff]", char["c"]):
                        continue
                    view_box = pymupdf.Rect(char["bbox"]) * page.rotation_matrix
                    patch = page.get_pixmap(clip=view_box, dpi=144, colorspace=pymupdf.csGRAY)
                    if min(patch.samples, default=255) >= 24:
                        problems.append(f"第 {page.number + 1} 页的汉字 {char['c']!r} 没有可见笔画")
                        return


def _stream_bytes(contents: pikepdf.Object) -> bytes:
    if isinstance(contents, pikepdf.Array):
        return b"".join(item.read_bytes() for item in contents)
    return contents.read_bytes()


def _operator_name(item: object) -> str:
    if isinstance(item, pikepdf.ContentStreamInlineImage):
        return "INLINE"
    return str(getattr(item, "operator", item)).strip().lstrip("/")


def _instructions(page: pikepdf.Page) -> list[tuple[str, object]]:
    parsed: list[tuple[str, object]] = []
    for item in pikepdf.parse_content_stream(page):
        parsed.append((_operator_name(item), item))
    return parsed


def _ascii_fragments(stream: bytes) -> list[str]:
    fragments: list[str] = []
    for match in _HEX_TEXT.finditer(stream):
        encoded = match.group(1)
        if len(encoded) % 2 != 0:
            continue
        fragments.append(bytes.fromhex(encoded.decode("ascii")).decode("latin1"))
    return fragments


def _contains_ascii(stream: bytes, text: str) -> bool:
    if text.encode("ascii") in stream:
        return True
    lowered = stream.lower()
    return text.encode("ascii").hex().encode("ascii") in lowered


def _position_before_ascii(stream: bytes, text: str) -> tuple[float, float]:
    needle = text.encode("ascii").hex().encode("ascii")
    index = stream.lower().find(needle)
    if index < 0:
        raise CorpusVerificationError(f"内容流里没有 {text!r} 的十六进制文本")
    window = stream[max(0, index - 240) : index]
    matches = list(
        re.finditer(
            rb"([-+0-9.]+)\s+([-+0-9.]+)\s+([-+0-9.]+)\s+([-+0-9.]+)\s+"
            rb"([-+0-9.]+)\s+([-+0-9.]+)\s+Tm",
            window,
        )
    )
    if not matches:
        raise CorpusVerificationError(f"找不到 {text!r} 前面的 Tm")
    last = matches[-1]
    return float(last.group(5)), float(last.group(6))


def _inside(point: tuple[float, float], box: tuple[float, float, float, float]) -> bool:
    x, y = point
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _image_xrefs(doc: pymupdf.Document) -> list[int]:
    found: list[int] = []
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "Subtype")[1] == "/Image":
            found.append(xref)
    return found


def _check_common(doc: pymupdf.Document, spec: SampleSpec, problems: list[str]) -> None:
    if doc.page_count != spec.page_count:
        problems.append(f"页数应为 {spec.page_count}，实际 {doc.page_count}")
        return
    if doc.is_repaired:
        problems.append("重新打开时被判定为修复过的文件")
    for index, expected_texts in enumerate(spec.texts_by_page):
        page = doc[index]
        if page.rotation != spec.rotation:
            problems.append(f"第 {index + 1} 页旋转应为 {spec.rotation}，实际 {page.rotation}")
        text = page.get_text("text")
        for expected in expected_texts:
            if not _contains_text(text, expected):
                problems.append(f"第 {index + 1} 页缺少原文 {expected!r}，提取结果是 {text!r}")


def _check_font_pair(
    page: pymupdf.Page,
    regular_text: str,
    bold_text: str,
    family: str,
    problems: list[str],
) -> None:
    regular = _span_with(page, regular_text)
    bold = _span_with(page, bold_text)
    regular_font = str(regular["font"])
    bold_font = str(bold["font"])
    if family not in _compact_font(regular_font) or "Bold" in regular_font:
        problems.append(f"常规段落字体应为不含 Bold 的 {family}，实际 {regular_font}")
    if family not in _compact_font(bold_font) or "Bold" not in bold_font:
        problems.append(f"粗体段落字体应为 {family} Bold，实际 {bold_font}")


def _check_mixed(page: pymupdf.Page, problems: list[str]) -> None:
    chinese = _span_with(page, "中英混排")
    latin = _span_with(page, "Mixed Latin 2026")
    chinese_box = _numbers(chinese["bbox"])
    latin_box = _numbers(latin["bbox"])
    if "NotoSansSC" not in _compact_font(str(chinese["font"])):
        problems.append(f"中文片段字体应为 Noto Sans SC，实际 {chinese['font']}")
    latin_font = str(latin["font"])
    if "NimbusSans" not in _compact_font(latin_font) and "Helvetica" not in latin_font:
        problems.append(f"英文片段字体应为内置 Helvetica/Nimbus Sans，实际 {latin_font}")
    if latin_box[0] <= chinese_box[0]:
        problems.append("英文没有排在中文右侧")
    if abs(chinese_box[1] - latin_box[1]) > 2:
        problems.append("中英文字不在同一行")


def _check_columns(page: pymupdf.Page, problems: list[str]) -> None:
    left = _span_with(page, "左栏第一行")
    right = _span_with(page, "右栏第一行")
    left_box = _numbers(left["bbox"])
    right_box = _numbers(right["bbox"])
    if left_box[2] >= 300 or right_box[0] <= 300:
        problems.append(f"双栏没有分开：左 {left_box}，右 {right_box}")
    if abs(left_box[1] - right_box[1]) > 2:
        problems.append("两栏第一行不在同一高度")


def _check_overlay(page: pymupdf.Page, problems: list[str]) -> None:
    info = page.get_image_info(xrefs=True)
    if len(info) != 1 or info[0]["xref"] <= 0:
        problems.append(f"叠图页应有一个图像 XObject，实际 {info}")
        return
    image_box = _numbers(info[0]["bbox"])
    if not _near(image_box, tuple(OVERLAY_RECT), tolerance=1):
        problems.append(f"图片 bbox 应为 {tuple(OVERLAY_RECT)}，实际 {image_box}")
    text_box = _numbers(_span_with(page, "叠在图片上")["bbox"])
    center = ((text_box[0] + text_box[2]) / 2, (text_box[1] + text_box[3]) / 2)
    if not _inside(center, (image_box[0], image_box[1], image_box[2], image_box[3])):
        problems.append(f"文字中心 {center} 不在图片 {image_box} 内")
    stream = page.read_contents()
    do_at = stream.find(b"Do")
    text_at = stream.rfind(b"BT")
    if not (0 <= do_at < text_at):
        problems.append("内容流中的图片 Do 没有出现在文字之前")


def _check_clip(page: pymupdf.Page, pdf_page: pikepdf.Page, problems: list[str]) -> None:
    parsed = _instructions(pdf_page)
    names = [name for name, _item in parsed]
    if "W" not in names and "W*" not in names:
        problems.append(f"内容流没有裁剪操作符 W/W*，操作符是 {names}")
        return
    clip_at = names.index("W") if "W" in names else names.index("W*")
    rectangle_at = max(
        (index for index, name in enumerate(names[:clip_at]) if name == "re"), default=-1
    )
    do_at = next((index for index in range(clip_at + 1, len(names)) if names[index] == "Do"), -1)
    if rectangle_at < 0 or do_at < 0:
        problems.append("裁剪操作符前后没有找到 re 和 Do")
        return
    rect_operands = list(parsed[rectangle_at][1].operands)
    do_index = max(
        (index for index in range(rectangle_at, do_at) if names[index] == "cm"), default=-1
    )
    if do_index < 0:
        problems.append("图片 Do 前面没有 cm")
        return
    cm_operands = [float(value) for value in parsed[do_index][1].operands]
    clip_box = (
        float(rect_operands[0]),
        float(rect_operands[1]),
        float(rect_operands[0]) + float(rect_operands[2]),
        float(rect_operands[1]) + float(rect_operands[3]),
    )
    image_box = (
        cm_operands[4],
        cm_operands[5],
        cm_operands[4] + cm_operands[0],
        cm_operands[5] + cm_operands[3],
    )
    margin = 10.0
    if not (
        image_box[0] + margin < clip_box[0]
        and image_box[1] + margin < clip_box[1]
        and clip_box[2] < image_box[2] - margin
        and clip_box[3] < image_box[3] - margin
    ):
        problems.append(f"裁剪矩形 {clip_box} 没有严格落在图片矩形 {image_box} 内")
    pixmap = page.get_pixmap(dpi=72, alpha=False)
    inside = pixmap.pixel(200, 200)
    outside = pixmap.pixel(100, 100)
    if not _color_near(inside, (255, 0, 0)):
        problems.append(f"裁剪中心像素应为红色，实际 {inside}")
    if not _color_near(outside, (255, 255, 255)):
        problems.append(f"裁剪外、图片矩形内的像素应为白色，实际 {outside}")


def _check_inline(page: pymupdf.Page, pdf_page: pikepdf.Page, problems: list[str]) -> None:
    if page.get_images():
        problems.append(f"内联图页不应有图像 XObject，实际 {page.get_images()}")
    info = page.get_image_info(xrefs=True)
    if len(info) != 1 or info[0]["xref"] != 0:
        problems.append(f"get_image_info 应报告 xref 0 的内联图，实际 {info}")
    if INLINE_SAMPLES not in page.read_contents():
        problems.append("解码后的内容流里没有原始内联样本")
    inlines = [
        item
        for item in pikepdf.parse_content_stream(pdf_page)
        if isinstance(item, pikepdf.ContentStreamInlineImage)
    ]
    if len(inlines) != 1:
        problems.append(f"应解析出一个内联图像，实际 {len(inlines)} 个")
        return
    image = inlines[0].iimage
    if image.width != INLINE_WIDTH or image.height != INLINE_HEIGHT:
        problems.append(
            f"内联图尺寸应为 {INLINE_WIDTH}×{INLINE_HEIGHT}，实际 {image.width}×{image.height}"
        )
    payload = image.read_bytes()
    if not payload.startswith(INLINE_SAMPLES):
        problems.append("内联图样本字节与写入内容不一致")
    extra = payload[len(INLINE_SAMPLES) :]
    if extra not in {b"", b"\n", b" ", b"\r"}:
        problems.append(f"内联图数据在样本后还有非空白字节 {extra!r}")
    xobjects = pdf_page.get("/Resources", {}).get("/XObject", {})
    for xobject in xobjects.values():
        if xobject.get("/Subtype") == "/Image":
            problems.append("页面资源里仍有 Image XObject")
    pixmap = page.get_pixmap(dpi=72, alpha=False)
    pixel = pixmap.pixel(81, 189)
    if not _color_near(pixel, (40, 41, 42), tolerance=0):
        problems.append(f"内联图左上角色应为 (40, 41, 42)，实际 {pixel}")


def _check_shared_image(doc: pymupdf.Document, pdf: pikepdf.Pdf, problems: list[str]) -> None:
    left_images = doc[0].get_images(full=True)
    right_images = doc[1].get_images(full=True)
    if len(left_images) != 1 or len(right_images) != 1:
        problems.append(f"两页都应只有一张图，实际 {left_images} / {right_images}")
        return
    if left_images[0][0] != right_images[0][0]:
        problems.append(f"两页图片 xref 不同：{left_images[0][0]} 和 {right_images[0][0]}")
    image_xrefs = _image_xrefs(doc)
    if image_xrefs != [left_images[0][0]]:
        problems.append(f"全文图像对象应为同一个 xref，实际 {image_xrefs}")
    left_box = _numbers(doc[0].get_image_info()[0]["bbox"])
    right_box = _numbers(doc[1].get_image_info()[0]["bbox"])
    if _near(left_box, right_box, tolerance=0.5):
        problems.append("两页图片 bbox 相同，不能说明是同一对象的两次引用")
    if not _near(left_box, tuple(SHARED_RECTS[0]), 1) or not _near(
        right_box, tuple(SHARED_RECTS[1]), 1
    ):
        problems.append(f"图片位置异常：{left_box} / {right_box}")
    left_object = _only_image(pdf.pages[0])
    right_object = _only_image(pdf.pages[1])
    if left_object is None or right_object is None or left_object.objgen != right_object.objgen:
        problems.append("pikepdf 看到的两页图像对象不是同一个")
    pixmap0 = doc[0].get_pixmap(dpi=72, alpha=False)
    pixmap1 = doc[1].get_pixmap(dpi=72, alpha=False)
    if not _color_near(pixmap0.pixel(122, 150), (0, 140, 60)):
        problems.append(f"第一页共享图中心颜色异常：{pixmap0.pixel(122, 150)}")
    if not _color_near(pixmap1.pixel(370, 450), (0, 140, 60)):
        problems.append(f"第二页共享图中心颜色异常：{pixmap1.pixel(370, 450)}")


def _only_image(page: pikepdf.Page) -> pikepdf.Object | None:
    xobjects = page.get("/Resources", {}).get("/XObject", {})
    images = [item for item in xobjects.values() if item.get("/Subtype") == "/Image"]
    if len(images) != 1:
        return None
    return images[0]


def _only_form(page: pikepdf.Page) -> pikepdf.Object | None:
    xobjects = page.get("/Resources", {}).get("/XObject", {})
    forms = [item for item in xobjects.values() if item.get("/Subtype") == "/Form"]
    if len(forms) != 1:
        return None
    return forms[0]


def _check_form(doc: pymupdf.Document, pdf: pikepdf.Pdf, problems: list[str]) -> None:
    left = doc[0].get_xobjects()
    right = doc[1].get_xobjects()
    if len(left) != 1 or len(right) != 1 or left[0][0] != right[0][0]:
        problems.append(f"两页 Form xref 应相同且各只有一个，实际 {left} / {right}")
        return
    if doc.xref_get_key(left[0][0], "Subtype")[1] != "/Form":
        problems.append("共享对象的 Subtype 不是 Form")
    bbox = _numbers(left[0][3])
    if abs(bbox[3] - bbox[1] - 48) > 0.5:
        problems.append(f"页眉 Form 的高度应为 48，实际 bbox {bbox}")
    left_form = _only_form(pdf.pages[0])
    right_form = _only_form(pdf.pages[1])
    if left_form is None or right_form is None or left_form.objgen != right_form.objgen:
        problems.append("pikepdf 看到的两页 Form 不是同一个对象")
        return
    form_stream = left_form.read_bytes()
    page_stream = _stream_bytes(pdf.pages[0].Contents)
    if not _contains_ascii(form_stream, HEADER_ASCII):
        problems.append("Form 内容流里没有 SHARED-HEADER")
    if _contains_ascii(page_stream, HEADER_ASCII):
        problems.append("页面自己的内容流里出现了 SHARED-HEADER，页眉不是只存在于 Form")
    if b"/Hdr Do" not in page_stream and b"/Hdr" not in page_stream:
        problems.append("页面内容流没有调用共享 Form")
    if BODY_1.encode("ascii") not in page_stream and not _contains_ascii(page_stream, BODY_1):
        problems.append("第一页正文不在页面内容流中")
    second_stream = _stream_bytes(pdf.pages[1].Contents)
    if not _contains_ascii(second_stream, BODY_2) or _contains_ascii(second_stream, BODY_1):
        problems.append("第二页正文标记不正确")


def _check_rotation(doc: pymupdf.Document, problems: list[str]) -> None:
    page = doc[0]
    kind, value = doc.xref_get_key(page.xref, "Rotate")
    if kind != "int" or value != "90":
        problems.append(f"页面对象 /Rotate 应为 90，实际 {kind} {value}")
    if abs(page.rect.width - page.mediabox.height) > 0.5:
        problems.append("旋转后的显示宽度应等于 MediaBox 高度")
    if abs(page.rect.height - page.mediabox.width) > 0.5:
        problems.append("旋转后的显示高度应等于 MediaBox 宽度")


def _check_crop(doc: pymupdf.Document, pdf: pikepdf.Pdf, problems: list[str]) -> None:
    media = _numbers(doc.xref_get_key(doc[0].xref, "MediaBox")[1])
    crop = _numbers(doc.xref_get_key(doc[0].xref, "CropBox")[1])
    if not _near(media, MEDIA_BOX, 0.1) or not _near(crop, CROP_BOX, 0.1):
        problems.append(f"页面框应为 Media {MEDIA_BOX}、Crop {CROP_BOX}，实际 {media} / {crop}")
    pike_media = _numbers(pdf.pages[0].MediaBox)
    pike_crop = _numbers(pdf.pages[0].CropBox)
    if not _near(pike_media, MEDIA_BOX, 0.1) or not _near(pike_crop, CROP_BOX, 0.1):
        problems.append(f"pikepdf 读到的页面框不一致：{pike_media} / {pike_crop}")
    if abs(doc[0].rect.width - (CROP_BOX[2] - CROP_BOX[0])) > 0.5:
        problems.append("page.rect 宽度没有跟着 CropBox 缩小")
    stream = doc[0].read_contents()
    outside = _position_before_ascii(stream, OUTSIDE_MARKER)
    inside = _position_before_ascii(stream, INSIDE_MARKER)
    if _inside(outside, CROP_BOX):
        problems.append(f"{OUTSIDE_MARKER} 的 PDF 坐标 {outside} 仍在 CropBox 内")
    if not _inside(inside, CROP_BOX):
        problems.append(f"{INSIDE_MARKER} 的 PDF 坐标 {inside} 不在 CropBox 内")


def _check_subset(doc: pymupdf.Document, font_dir: Path, problems: list[str]) -> None:
    embedded: list[tuple[str, bytes]] = []
    for info in doc[0].get_fonts(full=True):
        content = doc.extract_font(info[0])[3]
        if content:
            embedded.append((str(info[3]), content))
    if len(embedded) != 1:
        names = [name for name, _content in embedded]
        problems.append(f"子集样本应嵌入恰好一种字体，实际 {names}")
        return
    base_font, content = embedded[0]
    if re.fullmatch(r"[A-Z]{6}\+Noto Sans SC Regular", base_font) is None:
        problems.append(f"子集字体名应为六位前缀加 Noto Sans SC Regular，实际 {base_font}")
    source_path = font_dir / "NotoSansSC-Regular.otf"
    source = pymupdf.Font(fontfile=str(source_path))
    loaded = pymupdf.Font(fontbuffer=content)
    if not source.has_glyph(ord(SUBSET_PRESENT)) or not source.has_glyph(ord(SUBSET_ABSENT)):
        problems.append("源字体里找不到用于对照的字形")
    if not loaded.has_glyph(ord(SUBSET_PRESENT)):
        problems.append("子集字体丢失了句子里的“集”")
    if loaded.has_glyph(ord(SUBSET_ABSENT)):
        problems.append("子集字体仍包含句子里没有的“龘”")
    if len(content) >= source_path.stat().st_size / 2:
        problems.append(f"嵌入字体仍有 {len(content)} 字节，不像是子集")


def _line_counts(page: pymupdf.Page) -> tuple[int, int]:
    horizontal = 0
    vertical = 0
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] != "l":
                continue
            start = _point(item[1])
            end = _point(item[2])
            if abs(start[1] - end[1]) < 0.8 and abs(start[0] - end[0]) > 50:
                horizontal += 1
            elif abs(start[0] - end[0]) < 0.8 and abs(start[1] - end[1]) > 50:
                vertical += 1
    return horizontal, vertical


def _check_table(page: pymupdf.Page, doc: pymupdf.Document, problems: list[str]) -> None:
    horizontal, vertical = _line_counts(page)
    if horizontal < 4 or vertical < 4:
        problems.append(f"表格线不足：横线 {horizontal}，竖线 {vertical}")
    builtin = [info for info in page.get_fonts(full=True) if info[4] == "china-ss"]
    if len(builtin) != 1:
        problems.append(f"表格应使用内置字体资源 china-ss，实际 {page.get_fonts(full=True)}")
    elif doc.extract_font(builtin[0][0])[3]:
        problems.append("china-ss 不应嵌入字体文件")
    tables = page.find_tables(vertical_strategy="lines", horizontal_strategy="lines")
    extracted = [table.extract() for table in tables.tables]
    expected = [list(row) for row in TABLE_CELLS]
    if extracted != [expected]:
        problems.append(f"find_tables() 结果应为 {expected}，实际 {extracted}")


def verify_sample(path: Path, spec: SampleSpec, font_dir: Path) -> list[str]:
    """校验一个样本，返回问题列表。空列表表示通过。"""
    problems: list[str] = []
    doc = pymupdf.open(path)
    try:
        _check_common(doc, spec, problems)
        for corpus_page in doc:
            _check_visible_chinese(corpus_page, problems)
        if problems:
            return problems
        with pikepdf.open(path) as pdf:
            syntax = pdf.check_pdf_syntax()
            if syntax:
                problems.append("pikepdf 语法检查：" + "；".join(syntax))
            page = doc[0]
            if spec.sample_id == "zh_serif":
                _check_font_pair(page, "宋体段落", "粗体宋体", "NotoSerifSC", problems)
            elif spec.sample_id == "zh_sans":
                _check_font_pair(page, "黑体段落", "粗体黑体", "NotoSansSC", problems)
            elif spec.sample_id == "zh_en_mixed":
                _check_mixed(page, problems)
            elif spec.sample_id == "two_column":
                _check_columns(page, problems)
            elif spec.sample_id == "text_over_image":
                _check_overlay(page, problems)
            elif spec.sample_id == "clipped_image":
                _check_clip(page, pdf.pages[0], problems)
            elif spec.sample_id == "inline_image":
                _check_inline(page, pdf.pages[0], problems)
            elif spec.sample_id == "shared_image":
                _check_shared_image(doc, pdf, problems)
            elif spec.sample_id == "rotated_90":
                _check_rotation(doc, problems)
            elif spec.sample_id == "cropbox_offset":
                _check_crop(doc, pdf, problems)
            elif spec.sample_id == "shared_form_header":
                _check_form(doc, pdf, problems)
            elif spec.sample_id == "subset_font":
                _check_subset(doc, font_dir, problems)
            elif spec.sample_id == "table":
                _check_table(page, doc, problems)
            else:
                problems.append(f"没有校验器：{spec.sample_id}")
    except CorpusVerificationError as exc:
        problems.extend(exc.problems)
    finally:
        doc.close()
    return problems


def verify_corpus(dest: Path, font_dir: Path | None = None) -> list[str]:
    """校验目录中的全部合成样本和 manifest。"""
    directory = font_dir if font_dir is not None else default_font_dir()
    problems: list[str] = []
    manifest_path = dest / "manifest.json"
    if not manifest_path.is_file():
        problems.append(f"缺少 {manifest_path}")
    else:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        ids = [item["id"] for item in payload["samples"]]
        expected_ids = [spec.sample_id for spec in SAMPLES]
        if ids != expected_ids:
            problems.append(f"manifest 样本顺序应为 {expected_ids}，实际 {ids}")
    for spec in SAMPLES:
        path = dest / spec.filename
        if not path.is_file():
            problems.append(f"缺少 {path}")
            continue
        for problem in verify_sample(path, spec, directory):
            problems.append(f"{spec.sample_id}: {problem}")
    return problems


def require_corpus(dest: Path, font_dir: Path | None = None) -> None:
    """校验失败时抛出包含全部问题的异常。"""
    problems = verify_corpus(dest, font_dir)
    if problems:
        raise CorpusVerificationError(problems)


def sample_for(sample_id: str) -> SampleSpec:
    """按编号取出样本说明。"""
    return SAMPLE_BY_ID[sample_id]
