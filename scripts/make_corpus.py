"""按阶段 0.1 生成合成 PDF 语料。

样本只用 ``assets/fonts`` 里的 Noto 静态 OTF 和 PyMuPDF 内置字体，不读取系统字体。
每个文件在写入后调用 ``subset_fonts(fallback=True)``。MuPDF 自带的子集化对这批
CFF 字体会失败，fontTools 回退路径才会真正裁掉未使用的字形。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pymupdf

from fetch_fonts import (
    FONTS,
    FontChecksumError,
    FontError,
    default_font_dir,
    sha256_file,
)
from noto_cff import normalize_noto

logger = logging.getLogger("frpdf.make_corpus")

PAGE_WIDTH = 612.0
PAGE_HEIGHT = 792.0
HEADER_HEIGHT = 48.0
CREATOR = "FRPDF make_corpus 0.1"
METADATA_DATE = "D:20261123000000Z"

SERIF_REGULAR_TEXT = "宋体段落：横排中文使用衬线字体。"
SERIF_BOLD_TEXT = "这是同一页上的粗体宋体。"
SANS_REGULAR_TEXT = "黑体段落：横排中文使用无衬线字体。"
SANS_BOLD_TEXT = "这是同一页上的粗体黑体。"
MIXED_CHINESE = "中英混排"
MIXED_LATIN = "Mixed Latin 2026"
LEFT_LINE_1 = "左栏第一行"
LEFT_LINE_2 = "左栏第二行"
RIGHT_LINE_1 = "右栏第一行"
RIGHT_LINE_2 = "右栏第二行"
OVERLAY_TEXT = "叠在图片上"
INLINE_LABEL = "内联图片旁边的文字"
CLIP_LABEL = "裁剪路径外的图片像素不应出现"
ROTATED_TEXT = "旋转九十度的页面"
CROP_INSIDE_TEXT = "裁剪框内的文字"
INSIDE_MARKER = "INSIDE-CROP"
OUTSIDE_MARKER = "OUTSIDE-CROP"
HEADER_ASCII = "SHARED-HEADER"
HEADER_CHINESE = "共享页眉"
BODY_1 = "PAGE-1-BODY"
BODY_2 = "PAGE-2-BODY"
BODY_1_CHINESE = "第一页正文"
BODY_2_CHINESE = "第二页正文"
SHARED_IMAGE_PAGE_1 = "第一页的共享图片"
SHARED_IMAGE_PAGE_2 = "第二页的共享图片"
SUBSET_TEXT = "子集字体样本：只应嵌入这些字。"
SUBSET_PRESENT = "集"
SUBSET_ABSENT = "龘"

# 页面坐标，原点在左上，y 向下。CropBox 由 PyMuPDF 换成 PDF 坐标。
CROP_INPUT = (72.0, 92.0, 540.0, 648.0)
# set_cropbox 在 612×792 页面上写出的 PDF CropBox。
CROP_BOX = (72.0, 144.0, 540.0, 700.0)
MEDIA_BOX = (0.0, 0.0, PAGE_WIDTH, PAGE_HEIGHT)
OUTSIDE_POINT = (18.0, 760.0)
INSIDE_POINT = (120.0, 200.0)
CROP_CHINESE_POINT = (120.0, 250.0)

INLINE_WIDTH = 4
INLINE_HEIGHT = 4
INLINE_SAMPLES = bytes(range(40, 40 + INLINE_WIDTH * INLINE_HEIGHT * 3))
INLINE_RECT = pymupdf.Rect(72, 180, 144, 252)

IMAGE_RECT = pymupdf.Rect(80, 80, 320, 320)
CLIP_RECT = pymupdf.Rect(140, 140, 260, 260)
OVERLAY_RECT = pymupdf.Rect(80, 180, 420, 420)
SHARED_RECTS = (
    pymupdf.Rect(72, 100, 172, 200),
    pymupdf.Rect(320, 400, 420, 500),
)

TABLE_ORIGIN = (72.0, 160.0)
TABLE_CELL = (120.0, 36.0)
TABLE_CELLS = (
    ("品名", "数量", "单价"),
    ("钢笔", "2", "12.50"),
    ("纸张", "10", "3.00"),
)

_IMAGE_BLOCK = re.compile(
    rb"q\s+(?P<cm>[0-9.+\-]+(?:\s+[0-9.+\-]+){5}\s+cm)\s+/(?P<name>[A-Za-z0-9]+)\s+Do\s+Q",
    re.S,
)

Builder = Callable[["pymupdf.Document", "FontFiles"], None]


class CorpusBuildError(RuntimeError):
    """合成样本无法按预期结构生成。"""


@dataclass(frozen=True)
class FontFiles:
    """语料允许使用的四个字体文件。"""

    sans_regular: Path
    sans_bold: Path
    serif_regular: Path
    serif_bold: Path


@dataclass(frozen=True)
class SampleSpec:
    """一份合成样本的名称和预期特征。"""

    sample_id: str
    filename: str
    title: str
    summary: str
    expected: tuple[str, ...]
    texts_by_page: tuple[tuple[str, ...], ...]
    page_count: int = 1
    rotation: int = 0


SAMPLES: tuple[SampleSpec, ...] = (
    SampleSpec(
        sample_id="zh_serif",
        filename="zh_serif.pdf",
        title="中文宋体段落",
        summary="Noto Serif SC 的 Regular 与 Bold 各写一段横排中文。",
        expected=(
            "两段文字都能按原文提取。",
            "Regular 段的字体名包含 Noto Serif SC，且不含 Bold。",
            "Bold 段的字体名包含 Noto Serif SC 和 Bold。",
        ),
        texts_by_page=((SERIF_REGULAR_TEXT, SERIF_BOLD_TEXT),),
    ),
    SampleSpec(
        sample_id="zh_sans",
        filename="zh_sans.pdf",
        title="中文黑体段落",
        summary="Noto Sans SC 的 Regular 与 Bold 各写一段横排中文。",
        expected=(
            "两段文字都能按原文提取。",
            "Regular 段的字体名包含 Noto Sans SC，且不含 Bold。",
            "Bold 段的字体名包含 Noto Sans SC 和 Bold。",
        ),
        texts_by_page=((SANS_REGULAR_TEXT, SANS_BOLD_TEXT),),
    ),
    SampleSpec(
        sample_id="zh_en_mixed",
        filename="zh_en_mixed.pdf",
        title="中英混排",
        summary=(
            "同一基线上，中文用 Noto Sans SC，"
            "英文用 PyMuPDF 内置 Helvetica（MuPDF 记为 Nimbus Sans）。"
        ),
        expected=(
            "中文和英文都能提取，并且位于同一行。",
            "英文字段在中文字段右侧。",
            "中文字体名包含 Noto Sans SC，英文字体是内置的 Helvetica / Nimbus Sans。",
        ),
        texts_by_page=((MIXED_CHINESE, MIXED_LATIN),),
    ),
    SampleSpec(
        sample_id="two_column",
        filename="two_column.pdf",
        title="双栏",
        summary="左右两栏各两行中文，中间留出空档。",
        expected=(
            "四行文字都能提取。",
            "左栏文字的右边界在页面中线以左，右栏文字的左边界在中线以右。",
            "两栏第一行的基线高度一致。",
        ),
        texts_by_page=((LEFT_LINE_1, LEFT_LINE_2, RIGHT_LINE_1, RIGHT_LINE_2),),
    ),
    SampleSpec(
        sample_id="text_over_image",
        filename="text_over_image.pdf",
        title="图片上叠文字",
        summary="先画一张实色图片，再把文字画在图片矩形内部。",
        expected=(
            "页面有一个 Image XObject，文字中心落在该图片的 bbox 内。",
            "内容流里图片的 Do 出现在这段文字之前，因此文字盖在图片上。",
        ),
        texts_by_page=((OVERLAY_TEXT,),),
    ),
    SampleSpec(
        sample_id="clipped_image",
        filename="clipped_image.pdf",
        title="带裁剪路径的图片",
        summary="图片矩形大于裁剪矩形，裁剪用 W 操作符而不是把图片本身裁小。",
        expected=(
            "内容流在图片 Do 之前有 re、W、n。",
            "W 使用的矩形严格位于图片放置矩形内部。",
            "裁剪矩形中心像素是图片颜色，图片矩形内但裁剪外的像素仍是页面底色。",
        ),
        texts_by_page=((CLIP_LABEL,),),
    ),
    SampleSpec(
        sample_id="inline_image",
        filename="inline_image.pdf",
        title="内联图片",
        summary="4×4 的 RGB 样本直接写在内容流的 BI/ID/EI 里，不建 Image XObject。",
        expected=(
            "pikepdf 解析出恰好一个内联图像，宽高为 4×4，样本字节与写入时一致。",
            "page.get_images() 为空，get_image_info() 给出的 xref 为 0。",
            "页面 Resources 里没有 Subtype 为 Image 的 XObject。",
        ),
        texts_by_page=((INLINE_LABEL,),),
    ),
    SampleSpec(
        sample_id="shared_image",
        filename="shared_image.pdf",
        title="多页共享图片",
        summary="两页把同一张图片放在不同位置。",
        expected=(
            "两页 get_images() 返回同一个 xref。",
            "pikepdf 中两页 Image XObject 的对象号相同，全文只有这一个图像对象。",
            "两页上的图片 bbox 不同。",
        ),
        texts_by_page=((SHARED_IMAGE_PAGE_1,), (SHARED_IMAGE_PAGE_2,)),
        page_count=2,
    ),
    SampleSpec(
        sample_id="rotated_90",
        filename="rotated_90.pdf",
        title="旋转 90° 的页面",
        summary="文字仍按未旋转的用户空间书写，页面字典带 /Rotate 90。",
        expected=(
            "page.rotation 为 90，页面对象的 /Rotate 为 90。",
            "显示用的 page.rect 宽高与 MediaBox 对调。",
            "文字仍能按原文提取。",
        ),
        texts_by_page=((ROTATED_TEXT,),),
        rotation=90,
    ),
    SampleSpec(
        sample_id="cropbox_offset",
        filename="cropbox_offset.pdf",
        title="CropBox 偏移",
        summary="MediaBox 是整页，CropBox 的左下角离开原点，框外另有一段标记。",
        expected=(
            "MediaBox 为 [0 0 612 792]，CropBox 为 [72 144 540 700]。",
            "OUTSIDE-CROP 的文字位置在 CropBox 之外，INSIDE-CROP 在 CropBox 之内。",
            "框内中文可以提取。",
        ),
        texts_by_page=((INSIDE_MARKER, CROP_INSIDE_TEXT),),
    ),
    SampleSpec(
        sample_id="shared_form_header",
        filename="shared_form_header.pdf",
        title="多页共享的页眉 Form",
        summary="页眉画在一个 Form XObject 里，两页的 Do 引用这同一个对象。",
        expected=(
            "两页的 Form XObject 对象号相同，Subtype 为 Form，BBox 高度为 48。",
            "SHARED-HEADER 出现在 Form 的内容流中，不出现在页面自己的内容流中。",
            "两页都能提取到同一句页眉，正文各不相同。",
        ),
        texts_by_page=(
            (HEADER_ASCII, HEADER_CHINESE, BODY_1, BODY_1_CHINESE),
            (HEADER_ASCII, HEADER_CHINESE, BODY_2, BODY_2_CHINESE),
        ),
        page_count=2,
    ),
    SampleSpec(
        sample_id="subset_font",
        filename="subset_font.pdf",
        title="子集字体",
        summary="写入一句中文后调用 subset_fonts，未使用的字形不再留在嵌入字体里。",
        expected=(
            "嵌入字体的 BaseFont 带六位大写子集前缀。",
            "原文仍能提取。",
            "用过的“集”仍有字形，源字体里有、句子里没有的“龘”已被去掉。",
            "嵌入字体小于源 OTF 的一半。",
        ),
        texts_by_page=((SUBSET_TEXT,),),
    ),
    SampleSpec(
        sample_id="table",
        filename="table.pdf",
        title="带表格的页面",
        summary="用矢量线画 3×3 表格，单元格文字使用 PyMuPDF 内置 china-ss。",
        expected=(
            "横线和竖线各至少 4 条。",
            "单元格字体资源名是 china-ss，并且没有嵌入字体文件。",
            "find_tables() 读回的单元格与写入内容一致。",
        ),
        texts_by_page=(tuple(cell for row in TABLE_CELLS for cell in row),),
    ),
)

SAMPLE_BY_ID = {spec.sample_id: spec for spec in SAMPLES}


def repo_root() -> Path:
    """返回仓库根目录。"""
    return Path(__file__).resolve().parents[1]


def default_corpus_dir() -> Path:
    """返回入库的合成样本目录。"""
    return repo_root() / "tests" / "corpus" / "synthetic"


def load_font_files(font_dir: Path | None = None) -> FontFiles:
    """读取并校验四份 OTF。校验不符时拒绝生成。"""
    directory = font_dir if font_dir is not None else default_font_dir()
    resolved: dict[str, Path] = {}
    for spec in FONTS:
        path = directory / spec.filename
        if not path.is_file():
            raise FontError(
                f"缺少字体 {path}。请先运行 python scripts/fetch_fonts.py，"
                "或把校验和一致的文件放到该目录。"
            )
        actual = sha256_file(path)
        if actual != spec.sha256:
            raise FontChecksumError(path, spec.sha256, actual)
        resolved[spec.filename] = path
    return FontFiles(
        sans_regular=resolved["NotoSansSC-Regular.otf"],
        sans_bold=resolved["NotoSansSC-Bold.otf"],
        serif_regular=resolved["NotoSerifSC-Regular.otf"],
        serif_bold=resolved["NotoSerifSC-Bold.otf"],
    )


def pdf_rect(page: pymupdf.Page, rect: pymupdf.Rect) -> pymupdf.Rect:
    """用页面变换矩阵把左上原点的矩形变到 PDF 用户空间。"""
    mapped = pymupdf.Rect(rect) * ~page.transformation_matrix
    mapped.normalize()
    return mapped


def new_page(doc: pymupdf.Document, *, height: float = PAGE_HEIGHT) -> int:
    """增加一页并返回页码。之后的操作都重新取 ``doc[页码]``。"""
    page = doc.new_page(width=PAGE_WIDTH, height=height)
    return page.number


@lru_cache(maxsize=4)
def _noto_face(fontfile: Path) -> pymupdf.Font:
    return pymupdf.Font(fontbuffer=normalize_noto(fontfile.read_bytes()))


def write_font_line(
    doc: pymupdf.Document,
    page_number: int,
    point: tuple[float, float],
    text: str,
    fontfile: Path,
    fontsize: float,
) -> None:
    """用指定字体文件写一行横排文字。"""
    page = doc[page_number]
    writer = pymupdf.TextWriter(page.rect)
    writer.append(point, text, font=_noto_face(fontfile), fontsize=fontsize)
    writer.write_text(page, color=(0, 0, 0))


def solid_png(color: tuple[int, int, int], size: int = 32) -> bytes:
    """做一张不依赖 Pillow 的实色 PNG。"""
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size), 0)
    pixmap.set_rect(pixmap.irect, color)
    return pixmap.tobytes("png")


def replace_contents(doc: pymupdf.Document, page_number: int, data: bytes) -> None:
    """把页面内容换成一个新建的流，避免改到可能被共享的旧流。"""
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, data)
    doc[page_number].set_contents(xref)


def _require_indirect(doc: pymupdf.Document, xref: int, key: str) -> int:
    kind, value = doc.xref_get_key(xref, key)
    if kind != "xref":
        raise CorpusBuildError(f"对象 {xref} 的 /{key} 不是间接引用，而是 {kind}")
    return int(value.split()[0])


def build_zh_serif(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 140), SERIF_REGULAR_TEXT, fonts.serif_regular, 18)
    write_font_line(doc, page_number, (72, 180), SERIF_BOLD_TEXT, fonts.serif_bold, 18)


def build_zh_sans(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 140), SANS_REGULAR_TEXT, fonts.sans_regular, 18)
    write_font_line(doc, page_number, (72, 180), SANS_BOLD_TEXT, fonts.sans_bold, 18)


def build_zh_en_mixed(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    page = doc[page_number]
    size = 18.0
    chinese = MIXED_CHINESE + " "
    chinese_font = _noto_face(fonts.sans_regular)
    latin_font = pymupdf.Font("helv")
    chinese_width = chinese_font.text_length(chinese, fontsize=size)
    writer = pymupdf.TextWriter(page.rect)
    writer.append((72, 160), chinese, font=chinese_font, fontsize=size)
    writer.append((72 + chinese_width, 160), MIXED_LATIN, font=latin_font, fontsize=size)
    writer.write_text(page, color=(0, 0, 0))


def build_two_column(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 150), LEFT_LINE_1, fonts.sans_regular, 16)
    write_font_line(doc, page_number, (72, 180), LEFT_LINE_2, fonts.sans_regular, 16)
    write_font_line(doc, page_number, (340, 150), RIGHT_LINE_1, fonts.sans_regular, 16)
    write_font_line(doc, page_number, (340, 180), RIGHT_LINE_2, fonts.sans_regular, 16)


def build_text_over_image(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    doc[page_number].insert_image(
        OVERLAY_RECT,
        stream=solid_png((20, 70, 170)),
        alpha=0,
        keep_proportion=False,
    )
    write_font_line(doc, page_number, (120, 300), OVERLAY_TEXT, fonts.sans_bold, 20)


def build_clipped_image(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    doc[page_number].insert_image(
        IMAGE_RECT,
        stream=solid_png((255, 0, 0)),
        alpha=0,
        keep_proportion=False,
    )
    placed = pdf_rect(doc[page_number], CLIP_RECT)
    clip_ops = (
        f"{placed.x0:.4f} {placed.y0:.4f} {placed.width:.4f} {placed.height:.4f} re\nW\nn\n"
    ).encode()
    stream = doc[page_number].read_contents()
    match = _IMAGE_BLOCK.search(stream)
    if match is None:
        raise CorpusBuildError("插入图片后没有找到可包裹裁剪路径的 Do 块")

    def replacer(found: re.Match[bytes]) -> bytes:
        return b"q\n" + clip_ops + found.group("cm") + b"\n/" + found.group("name") + b" Do\nQ"

    rewritten, count = _IMAGE_BLOCK.subn(replacer, stream, count=1)
    if count != 1:
        raise CorpusBuildError("裁剪路径没有写进图片的内容流")
    replace_contents(doc, page_number, rewritten)
    write_font_line(doc, page_number, (72, 48), CLIP_LABEL, fonts.sans_regular, 14)


def build_inline_image(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 100), INLINE_LABEL, fonts.sans_regular, 16)
    placed = pdf_rect(doc[page_number], INLINE_RECT)
    piece = (
        f"q\n{placed.width:.4f} 0 0 {placed.height:.4f} {placed.x0:.4f} {placed.y0:.4f} cm\n"
        f"BI\n/W {INLINE_WIDTH}\n/H {INLINE_HEIGHT}\n/CS /RGB\n/BPC 8\nID\n"
    ).encode()
    piece += INLINE_SAMPLES + b"\nEI\nQ\n"
    replace_contents(doc, page_number, doc[page_number].read_contents() + b"\n" + piece)


def build_shared_image(doc: pymupdf.Document, fonts: FontFiles) -> None:
    first = new_page(doc)
    second = new_page(doc)
    xref = doc[first].insert_image(
        SHARED_RECTS[0],
        stream=solid_png((0, 140, 60)),
        alpha=0,
        keep_proportion=False,
    )
    reused = doc[second].insert_image(SHARED_RECTS[1], xref=xref, keep_proportion=False)
    if reused != xref:
        raise CorpusBuildError(f"第二页没有复用图片对象：{xref} 和 {reused}")
    write_font_line(doc, first, (72, 72), SHARED_IMAGE_PAGE_1, fonts.sans_regular, 14)
    write_font_line(doc, second, (72, 72), SHARED_IMAGE_PAGE_2, fonts.sans_regular, 14)


def build_rotated_90(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 140), ROTATED_TEXT, fonts.serif_regular, 18)
    doc[page_number].set_rotation(90)


def build_cropbox_offset(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    page = doc[page_number]
    page.insert_text(OUTSIDE_POINT, OUTSIDE_MARKER, fontname="helv", fontsize=12)
    page.insert_text(INSIDE_POINT, INSIDE_MARKER, fontname="helv", fontsize=12)
    write_font_line(doc, page_number, CROP_CHINESE_POINT, CROP_INSIDE_TEXT, fonts.serif_regular, 16)
    doc[page_number].set_cropbox(pymupdf.Rect(*CROP_INPUT))


def _attach_form(doc: pymupdf.Document, page_number: int, form_xref: int) -> None:
    resources_xref = _require_indirect(doc, doc[page_number].xref, "Resources")
    doc.xref_set_key(resources_xref, "XObject", f"<< /Hdr {form_xref} 0 R >>")
    offset = PAGE_HEIGHT - HEADER_HEIGHT
    placement = f"q\n1 0 0 1 0 {offset:.0f} cm\n/Hdr Do\nQ\n".encode()
    replace_contents(doc, page_number, placement + doc[page_number].read_contents())


def build_shared_form_header(doc: pymupdf.Document, fonts: FontFiles) -> None:
    header = new_page(doc, height=HEADER_HEIGHT)
    doc[header].insert_text((36, 30), HEADER_ASCII, fontname="helv", fontsize=12)
    write_font_line(doc, header, (190, 30), HEADER_CHINESE, fonts.sans_regular, 12)
    first = new_page(doc)
    second = new_page(doc)
    doc[first].insert_text((72, 180), BODY_1, fontname="helv", fontsize=14)
    doc[second].insert_text((72, 180), BODY_2, fontname="helv", fontsize=14)
    write_font_line(doc, first, (72, 220), BODY_1_CHINESE, fonts.sans_regular, 16)
    write_font_line(doc, second, (72, 220), BODY_2_CHINESE, fonts.sans_regular, 16)
    resources = doc.xref_get_key(doc[header].xref, "Resources")
    if resources[0] != "xref":
        raise CorpusBuildError("页眉页的 Resources 不是间接对象，无法交给共享 Form")
    form_xref = doc.get_new_xref()
    bbox = f"[0 0 {PAGE_WIDTH:.0f} {HEADER_HEIGHT:.0f}]"
    doc.update_object(
        form_xref,
        f"<< /Type /XObject /Subtype /Form /BBox {bbox} /Resources {resources[1]} >>",
    )
    doc.update_stream(form_xref, doc[header].read_contents())
    doc.delete_page(header)
    _attach_form(doc, first - 1, form_xref)
    _attach_form(doc, second - 1, form_xref)


def build_subset_font(doc: pymupdf.Document, fonts: FontFiles) -> None:
    page_number = new_page(doc)
    write_font_line(doc, page_number, (72, 140), SUBSET_TEXT, fonts.sans_regular, 18)


def build_table(doc: pymupdf.Document, fonts: FontFiles) -> None:
    del fonts
    page_number = new_page(doc)
    page = doc[page_number]
    origin_x, origin_y = TABLE_ORIGIN
    cell_w, cell_h = TABLE_CELL
    rows = len(TABLE_CELLS)
    cols = len(TABLE_CELLS[0])
    shape = page.new_shape()
    for row in range(rows + 1):
        y = origin_y + row * cell_h
        shape.draw_line(
            pymupdf.Point(origin_x, y),
            pymupdf.Point(origin_x + cols * cell_w, y),
        )
    for col in range(cols + 1):
        x = origin_x + col * cell_w
        shape.draw_line(
            pymupdf.Point(x, origin_y),
            pymupdf.Point(x, origin_y + rows * cell_h),
        )
    shape.finish(color=(0, 0, 0), width=1)
    shape.commit()
    for row_index, row in enumerate(TABLE_CELLS):
        for col_index, value in enumerate(row):
            doc[page_number].insert_text(
                (
                    origin_x + col_index * cell_w + 8,
                    origin_y + row_index * cell_h + 24,
                ),
                value,
                fontname="china-ss",
                fontsize=12,
            )


BUILDERS: dict[str, Builder] = {
    "zh_serif": build_zh_serif,
    "zh_sans": build_zh_sans,
    "zh_en_mixed": build_zh_en_mixed,
    "two_column": build_two_column,
    "text_over_image": build_text_over_image,
    "clipped_image": build_clipped_image,
    "inline_image": build_inline_image,
    "shared_image": build_shared_image,
    "rotated_90": build_rotated_90,
    "cropbox_offset": build_cropbox_offset,
    "shared_form_header": build_shared_form_header,
    "subset_font": build_subset_font,
    "table": build_table,
}


def _finish(doc: pymupdf.Document, path: Path, sample_id: str) -> None:
    doc.set_metadata(
        {
            "title": path.stem,
            "creator": CREATOR,
            "producer": CREATOR,
            "creationDate": METADATA_DATE,
            "modDate": METADATA_DATE,
        }
    )
    # 前缀来自随机数。固定种子后，同一份样本每次生成的子集名一致。
    random.seed(f"frpdf-0.1-{sample_id}")
    doc.subset_fonts(fallback=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    doc.save(temporary, garbage=3, deflate=True, use_objstms=1)
    os.replace(temporary, path)


def build_sample(sample_id: str, dest: Path, fonts: FontFiles) -> Path:
    """生成一个样本并返回 PDF 路径。"""
    spec = SAMPLE_BY_ID[sample_id]
    doc = pymupdf.open()
    try:
        BUILDERS[sample_id](doc, fonts)
        output = dest / spec.filename
        _finish(doc, output, sample_id)
    finally:
        if not doc.is_closed:
            doc.close()
    logger.info("已生成 %s （%s 字节）", output, output.stat().st_size)
    return output


def manifest_payload() -> dict[str, object]:
    """给出每份样本的预期特征，供人和 ``--check`` 对照。"""
    return {
        "stage": "0.1",
        "page_size": [PAGE_WIDTH, PAGE_HEIGHT],
        "subset": (
            "每个文件保存前调用 Document.subset_fonts(fallback=True)。"
            "内置区域 OTF 在写入前将 CFF 的 CID 对齐 GID，保留对应轮廓。"
            "MuPDF 默认的 pdf_subset_fonts2 对 Noto CJK 静态 OTF 会报 "
            "Reserved charstring byte / Index bounds，字体保持原样；"
            "fallback 改由 fontTools 裁剪未使用字形。"
        ),
        "text_extraction": (
            "用这些 Noto OTF 写出的部分汉字，MuPDF 提取到的是兼容区码位："
            "落→U+F918、行→U+FA08、路→U+F937、不→U+F967。"
            "NFKC 规范化后与写入的字符相同。内置 china-ss 没有这个现象。"
        ),
        "samples": [
            {
                "id": spec.sample_id,
                "file": spec.filename,
                "title": spec.title,
                "summary": spec.summary,
                "page_count": spec.page_count,
                "rotation": spec.rotation,
                "texts_by_page": [list(page) for page in spec.texts_by_page],
                "expected": list(spec.expected),
            }
            for spec in SAMPLES
        ],
    }


def write_manifest(dest: Path) -> Path:
    """把预期特征写到样本目录的 manifest.json。"""
    path = dest / "manifest.json"
    path.write_text(
        json.dumps(manifest_payload(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def build_corpus(dest: Path, font_dir: Path | None = None) -> list[Path]:
    """生成全部合成样本和 manifest.json。"""
    fonts = load_font_files(font_dir)
    dest.mkdir(parents=True, exist_ok=True)
    written = [build_sample(spec.sample_id, dest, fonts) for spec in SAMPLES]
    written.append(write_manifest(dest))
    return written


def configure_stdio() -> None:
    """让 Windows 控制台按 UTF-8 显示中文日志。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            continue


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""
    parser = argparse.ArgumentParser(
        description="生成阶段 0.1 的合成 PDF 语料，或校验已生成的文件。"
    )
    parser.add_argument(
        "--dest", type=Path, default=None, help="输出目录，默认 tests/corpus/synthetic"
    )
    parser.add_argument("--fonts", type=Path, default=None, help="字体目录，默认 assets/fonts")
    parser.add_argument("--check", action="store_true", help="不重新生成，只校验目录里的样本")
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    configure_stdio()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    dest = args.dest if args.dest is not None else default_corpus_dir()
    try:
        if args.check:
            from corpus_verify import verify_corpus

            problems = verify_corpus(dest, args.fonts)
            if problems:
                for problem in problems:
                    logger.error("%s", problem)
                return 1
            logger.info("合成样本校验通过：%s", dest)
            return 0
        build_corpus(dest, args.fonts)
    except (FontError, CorpusBuildError, OSError):
        logger.exception("生成合成样本失败")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
