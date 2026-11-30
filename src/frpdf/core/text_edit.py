"""Apply verified, undoable PDF text edits from explicit page coordinates."""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import groupby
from math import isfinite

import pymupdf

from frpdf.core._source_glyphs import capture_source_glyphs, write_source_glyphs
from frpdf.core._stroke_redaction import UnsupportedStroke, apply_text_redactions
from frpdf.core._text_stream import append_donor_page, isolate_page_contents, new_stream
from frpdf.core._text_validation import (
    PIXEL_SCALE,
    Glyph,
    Inventory,
    dependencies_unchanged,
    glyphs,
    outside_preview_unchanged,
    outside_unchanged,
    raster,
    snapshot_dependencies,
    stroke_widths,
)
from frpdf.core.document import (
    PdfDocument,
    PdfHistoryError,
    PdfReadOnlyError,
    RenderedImage,
    _copy_pdf_graph,
)
from frpdf.core.fonts import FontRequest, FontResolutionError, FontResolver
from frpdf.core.geometry import Rect, full_page_for_text
from frpdf.core.text_layout import PositionedRun as PositionedRun
from frpdf.core.text_layout import RunStyle as RunStyle
from frpdf.core.text_layout import StyledText as StyledText
from frpdf.core.text_layout import layout_paragraphs as layout_paragraphs
from frpdf.core.text_model import (
    TextBlock,
    _document_edit_reason,
    _mark_block_read_only,
    extract_blocks,
)


class TextEditError(ValueError):
    """An edit request could not be completed without damaging the document."""


class TextEditSafetyError(TextEditError):
    """Verification blocked the edit and restored the document."""


@dataclass(frozen=True, slots=True)
class EditResult:
    """Bounds containing the old and new glyphs and their verified counts."""

    bbox: Rect
    removed: int
    inserted: int


def select_lines(block: TextBlock, start: int, stop: int) -> TextBlock:
    """Select a nonempty, contiguous range of paragraph lines, with zero-based indices."""
    if not 0 <= start < stop <= len(block.lines):
        raise TextEditError("请选择段落中连续且非空的行范围")
    lines = block.lines[start:stop]
    bounds = pymupdf.Rect()
    for line in lines:
        bounds |= pymupdf.Rect(line.bbox)
    return replace(block, bbox=tuple(bounds), lines=lines)


def _checked_block(document: PdfDocument, page_no: int, block: TextBlock) -> TextBlock:
    if page_no != block.page_no or block.revision != document.revision(page_no):
        raise TextEditError("文字段落已变化，请重新选择需要编辑的文字")
    parent = next((item for item in extract_blocks(document, page_no) if item.id == block.id), None)
    if parent is None:
        raise TextEditError("无法找到选中的文字段落")
    if parent.reason or block.reason:
        raise TextEditError(parent.reason or block.reason)
    for start in range(len(parent.lines) - len(block.lines) + 1):
        if block.lines and select_lines(parent, start, start + len(block.lines)) == block:
            return block
    raise TextEditError("选中的文字范围与当前页面不一致")


def _selected_origins(block: TextBlock) -> set[tuple[str, float, float]]:
    return {
        (char.text, round(char.origin[0], 3), round(char.origin[1], 3))
        for line in block.lines
        for span in line.spans
        for char in span.chars
        if not char.synthetic
    }


def _split_glyphs(entries: list[Glyph], block: TextBlock | None) -> tuple[list[Glyph], list[Glyph]]:
    if block is None:
        return [], entries
    chosen = _selected_origins(block)
    selected, neighbors = [], []
    for glyph in entries:
        key = glyph.char, round(glyph.start[0], 3), round(glyph.start[1], 3)
        (selected if key in chosen else neighbors).append(glyph)
    if not selected or len(selected) != len(chosen):
        raise TextEditSafetyError("无法唯一定位选区内的原文字")
    return selected, neighbors


def _neighbors(page: pymupdf.Page, unchanged: list[Glyph]) -> Inventory:
    actual = Inventory(glyphs(page))
    for expected in unchanged:
        if actual.take(expected, styled=True) is None:
            raise TextEditSafetyError("相邻文字被删除、移位或改变样式")
    return actual


def _has_widgets(page: pymupdf.Page) -> bool:
    return any(item[1] == pymupdf.PDF_ANNOT_WIDGET for item in page.annot_xrefs())


def _has_unsigned_signature_without_appearance(page: pymupdf.Page) -> bool:
    pdf = page.parent
    for xref, kind, _ in page.annot_xrefs():
        if kind != pymupdf.PDF_ANNOT_WIDGET or pdf.xref_get_key(xref, "AP")[0] != "null":
            continue
        native = pymupdf.mupdf.pdf_document_from_fz_document(pdf.this)
        field = native.pdf_load_object(xref)
        if (
            field.pdf_dict_gets_inheritable("FT").pdf_to_name() == "Sig"
            and field.pdf_dict_gets_inheritable("V").pdf_is_null()
        ):
            return True
    return False


def _erase(page: pymupdf.Page, block: TextBlock) -> pymupdf.Page:
    with full_page_for_text(page) as matrix:
        for line in block.lines:
            region = pymupdf.Rect(line.bbox) * matrix
            trim = region.height * 0.20
            region.y0 += trim
            region.y1 -= trim
            page.add_redact_annot(region, fill=False, cross_out=False)
        if not apply_text_redactions(page):
            raise TextEditSafetyError("未能确认原文字已涂销")
    if not _has_unsigned_signature_without_appearance(page):
        return page
    # Redaction clears the transient “Sign” label generated for empty widgets.
    try:
        return page.parent.reload_page(page)
    except AssertionError as error:
        raise TextEditSafetyError("无法重新载入空签名字段以核对外观") from error


def _style_key(run: PositionedRun) -> tuple[object, ...]:
    style = run.style
    bold = style.bold and not style.font.bold
    italic = style.italic and not style.font.italic
    return style.color, bold, run if italic else None


def _write_unicode_maps(
    page: pymupdf.Page, runs: Sequence[PositionedRun], fonts: dict[str, pymupdf.Font]
) -> None:
    maps: dict[str, dict[int, str]] = {}
    owners: dict[str, str] = {}
    for run in runs:
        fingerprint = run.style.font.fingerprint
        font = fonts[fingerprint]
        if owners.setdefault(font.name, fingerprint) != fingerprint:
            raise TextEditError("新文字使用了名称相同的不同字体")
        codes = maps.setdefault(font.name, {})
        for char in run.text:
            gid = font.has_glyph(ord(char), fallback=0)
            if not 0 < gid <= 65535 or codes.setdefault(gid, char) != char:
                raise TextEditError("当前字体用同一字形编码了不同字符")
    seen = set()
    xrefs = set()
    for xref, _, kind, name, _, encoding, _ in page.get_fonts(full=True):
        if xref in xrefs:
            continue
        if name not in maps or kind != "Type0" or encoding != "Identity-H":
            raise TextEditError("无法验证新文字的字体编码")
        seen.add(name)
        xrefs.add(xref)
        entries = [
            f"<{gid:04X}> <{char.encode('utf-16-be').hex()}>"
            for gid, char in sorted(maps[name].items())
        ]
        cmap = [
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
            "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
            "/CMapName /FRPDF-UCS def /CMapType 2 def",
            "1 begincodespacerange <0000> <FFFF> endcodespacerange",
        ]
        for index in range(0, len(entries), 100):
            part = entries[index : index + 100]
            cmap.extend([f"{len(part)} beginbfchar", *part, "endbfchar"])
        cmap.append("endcmap CMapName currentdict /CMap defineresource pop end end")
        ref = new_stream(page.parent, "\n".join(cmap).encode("ascii"))
        page.parent.xref_set_key(xref, "ToUnicode", f"{ref} 0 R")
    if seen != maps.keys():
        raise TextEditError("无法找到新文字的全部字体资源")


def _new_ink(donor: pymupdf.Page, runs: Sequence[PositionedRun]) -> list[Glyph]:
    fonts: dict[str, pymupdf.Font] = {}
    for run in runs:
        style = run.style
        if (
            not all(isfinite(value) for value in (run.x, run.baseline, style.size))
            or style.size <= 0
            or type(style.color) is not int
            or not 0 <= style.color <= 0xFFFFFF
            or not run.text
            or any(
                unicodedata.category(char) in {"Cc", "Cf", "Cs", "Mn", "Me"}
                or unicodedata.bidirectional(char) in {"R", "AL", "AN"}
                for char in run.text
            )
        ):
            raise TextEditError("写入的文字坐标、样式或字符不受支持")
        face = style.font
        if face.fingerprint not in fonts:
            fonts[face.fingerprint] = face.mupdf_font()
        if any(not fonts[face.fingerprint].has_glyph(ord(char), fallback=0) for char in run.text):
            raise TextEditError("选定字体缺少需要写入的字形")
    for (color, bold, slanted), group in groupby(runs, key=_style_key):
        writer = pymupdf.TextWriter(donor.rect)
        rgb = pymupdf.sRGB_to_pdf(color)
        for run in group:
            style = run.style
            font = fonts[style.font.fingerprint]
            writer.append((run.x, run.baseline), run.text, font=font, fontsize=style.size)
            width = font.text_length(run.text, fontsize=style.size)
            if style.underline or style.strike:
                offsets = []
                if style.underline:
                    offsets.append(style.size * 0.12)
                if style.strike:
                    offsets.append(-style.size * 0.34)
                for offset in offsets:
                    y = run.baseline + offset
                    donor.draw_line(
                        (run.x, y), (run.x + width, y), color=rgb, width=style.size * 0.05
                    )
        morph = None
        if slanted is not None:
            morph = (
                pymupdf.Point(slanted.x, slanted.baseline),
                pymupdf.Matrix(1, 0, 0.21, 1, 0, 0),
            )
        writer.write_text(donor, color=rgb, render_mode=2 if bold else 0, morph=morph, overlay=True)
    _write_unicode_maps(donor, runs, fonts)
    rendered = glyphs(donor)
    expected = Counter(char for run in runs for char in run.text if not char.isspace())
    if (
        not expected
        or Counter(item.char for item in rendered if not item.char.isspace()) != expected
    ):
        raise TextEditError("写入的文字与输入不一致，无法安全放置")
    return rendered


def _moved(entries: list[Glyph], delta: tuple[float, float]) -> list[Glyph]:
    dx, dy = delta
    return [
        replace(
            glyph,
            start=(glyph.start[0] + dx, glyph.start[1] + dy),
            box=tuple(pymupdf.Rect(glyph.box) + (dx, dy, dx, dy)),
        )
        for glyph in entries
    ]


def _new_bounds(
    before: TextBlock | None,
    written: list[Glyph],
    neighbors: list[Glyph],
    page: pymupdf.Page,
    *,
    check_overlap: bool,
) -> pymupdf.Rect:
    result = pymupdf.Rect(before.bbox) if before is not None else pymupdf.Rect()
    rows: dict[float, pymupdf.Rect] = {}
    for glyph in written:
        box = pymupdf.Rect(glyph.box)
        if not (page.rect + (-0.5, -0.5, 0.5, 0.5)).contains(box):
            raise TextEditError("新文字超出页面范围")
        result |= box
        if glyph.char.strip():
            rows.setdefault(round(glyph.start[1], 2), pymupdf.Rect())
            rows[round(glyph.start[1], 2)] |= box
    if check_overlap:
        boxes = [pymupdf.Rect(item.box) for item in neighbors if item.char.strip()]
        for row in rows.values():
            trim = row.height * 0.2
            row.y0 += trim
            row.y1 -= trim
            if any(row.intersects(box) for box in boxes):
                raise TextEditError("新文字将覆盖相邻段落")
    return result


def _preflight_page(document: PdfDocument, page_no: int) -> pymupdf.Page:
    document.revision(page_no)
    if reason := _document_edit_reason(document):
        raise TextEditError(reason)
    page = document._pdf[page_no]
    if page.rotation:
        raise TextEditError("页面已旋转，暂不支持编辑")
    if any(page.annots(types=[pymupdf.PDF_ANNOT_REDACT]) or ()):
        raise TextEditError("页面已有待执行的涂销标记")
    return page


def check_text_edit_page(document: PdfDocument, page_no: int) -> None:
    """Raise if the page cannot accept a text-edit draft."""
    _preflight_page(document, page_no)


def _copy_preview_page(scratch: pymupdf.Document, source: pymupdf.Page) -> pymupdf.Page:
    if _has_widgets(source):
        # Copying widgets can repair source form relationships. Let that happen only
        # on a detached graph, then verify that every pixel of the copy still matches.
        with _copy_pdf_graph(source.parent) as detached:
            return _copy_preview_page_with_group(scratch, detached[source.number], widgets=True)
    return _copy_preview_page_with_group(scratch, source, widgets=False)


def _copy_preview_page_with_group(
    scratch: pymupdf.Document, source: pymupdf.Page, *, widgets: bool
) -> pymupdf.Page:
    scratch.insert_pdf(
        source.parent, from_page=source.number, to_page=source.number, widgets=widgets
    )
    page = scratch[0]
    mu = pymupdf.mupdf
    original = mu.pdf_document_from_fz_document(source.parent.this)
    group = mu.pdf_dict_gets(mu.pdf_load_object(original, source.xref), "Group")
    if mu.pdf_is_null(group):
        return page

    # insert_pdf omits the page transparency group and its blending colorspace.
    target = mu.pdf_document_from_fz_document(scratch.this)
    graft = target.pdf_new_graft_map()
    mu.pdf_dict_puts(
        mu.pdf_load_object(target, page.xref), "Group", graft.pdf_graft_mapped_object(group)
    )
    return scratch.reload_page(page)


def _preview_raster(page: pymupdf.Page, matrix: pymupdf.Matrix) -> RenderedImage:
    pixmap = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False)
    return RenderedImage(pixmap.width, pixmap.height, pixmap.stride, pixmap.samples)


def render_edit_background(
    document: PdfDocument, page_no: int, block: TextBlock, scale: float
) -> RenderedImage:
    """Render a verified one-page preview with only the selected text removed."""
    if not isfinite(scale) or scale <= 0:
        raise ValueError("渲染比例须为有限的正数")
    block = _checked_block(document, page_no, block)
    source = _preflight_page(document, page_no)
    selected, unchanged = _split_glyphs(glyphs(source), block)
    removed_origins = {(round(g.start[0], 3), round(g.start[1], 3)) for g in selected}
    widths = stroke_widths(source, removed_origins)
    matrix = pymupdf.Matrix(PIXEL_SCALE, PIXEL_SCALE)
    try:
        before = _preview_raster(source, matrix)
        with pymupdf.open() as scratch:
            page = _copy_preview_page(scratch, source)
            if (page.rect, page.cropbox, page.mediabox, page.rotation) != (
                source.rect,
                source.cropbox,
                source.mediabox,
                source.rotation,
            ):
                raise TextEditSafetyError("复制页框与原页面不一致")
            if _preview_raster(page, matrix) != before:
                raise TextEditSafetyError("编辑预览副本的显示与原页面不一致")

            page = _erase(page, block)
            if _neighbors(page, unchanged).count:
                raise TextEditSafetyError("编辑预览未能完全移除原文字")
            if widths != stroke_widths(page, set()):
                raise TextEditSafetyError("编辑预览改变了相邻字形的描边")
            background = _preview_raster(page, matrix)
            if not outside_preview_unchanged(before, background, source.rect, block.bbox):
                raise TextEditSafetyError("编辑预览改变了文字范围外的页面像素")

            if scale != PIXEL_SCALE:
                return _preview_raster(page, pymupdf.Matrix(scale, scale))
            return background
    except UnsupportedStroke as error:
        raise TextEditSafetyError(str(error)) from error
    except (RuntimeError, pymupdf.mupdf.FzErrorBase) as error:
        raise TextEditError(f"无法安全生成文字编辑预览：{error}") from error


def _edit(
    document: PdfDocument,
    page_no: int,
    name: str,
    block: TextBlock | None,
    runs: Sequence[PositionedRun],
    *,
    delta: tuple[float, float] | None,
) -> EditResult:
    if block is not None:
        block = _checked_block(document, page_no, block)
    page = _preflight_page(document, page_no)
    try:
        selected, unchanged = _split_glyphs(glyphs(page), block)
    except TextEditSafetyError as error:
        if block is not None:
            _mark_block_read_only(document, block, f"自动校验未通过：{error}")
        raise
    before = raster(page)
    removed_origins = {(round(g.start[0], 3), round(g.start[1], 3)) for g in selected}
    before_widths = stroke_widths(page, removed_origins)
    with pymupdf.open() as donor:
        if runs:
            donor_page = donor.new_page(width=page.rect.width, height=page.rect.height)
            expected = _new_ink(donor_page, runs)
        elif delta is not None:
            expected = _moved(selected, delta)
        else:
            expected = []
        region = _new_bounds(
            block, expected, unchanged, page, check_overlap=bool(runs or delta and any(delta))
        )
        try:
            with document.operation(name):
                page = document._pdf[page_no]
                original_refs = snapshot_dependencies(page)
                original_shape = (tuple(page.rect), tuple(page.cropbox), page.rotation)
                source = capture_source_glyphs(page, selected) if delta is not None else None
                if delta is not None and source is None:
                    raise TextEditSafetyError("无法精确复用原字形和绘制样式")
                if source is not None and delta and any(delta) and source.has_nonrectangular_clip:
                    raise TextEditError("原文字带有非矩形裁剪路径，暂不支持移动")
                if block is not None:
                    isolate_page_contents(page)
                    page = _erase(page, block)
                    if _neighbors(page, unchanged).count:
                        raise TextEditSafetyError("原文字未完全删除")
                if runs:
                    append_donor_page(page, donor[0])
                elif source is not None and delta is not None:
                    write_source_glyphs(page, source, delta=delta)
                actual = _neighbors(page, unchanged)
                inserted_origins = set()
                for item in expected:
                    written = actual.take(item, styled=False)
                    if written is None:
                        raise TextEditSafetyError("写入文字的字符或基线与预期不一致")
                    inserted_origins.add((round(written.start[0], 3), round(written.start[1], 3)))
                if actual.count:
                    raise TextEditSafetyError("编辑后出现了额外的文字")
                if before_widths != stroke_widths(page, inserted_origins):
                    raise TextEditSafetyError("相邻字形的描边发生变化")
                if original_shape != (tuple(page.rect), tuple(page.cropbox), page.rotation):
                    raise TextEditSafetyError("文字编辑改变了原页面边界")
                if not dependencies_unchanged(page.parent, original_refs):
                    raise TextEditSafetyError("原有内容流或共享资源发生变化")
                if not outside_unchanged(before, raster(page), page.rect, tuple(region)):
                    raise TextEditSafetyError("编辑范围外的页面像素发生变化")
        except (UnsupportedStroke, TextEditSafetyError) as error:
            if block is not None:
                _mark_block_read_only(document, block, f"自动校验未通过：{error}")
            raise TextEditSafetyError(str(error)) from error
        except TextEditError:
            raise
        except (
            PdfReadOnlyError,
            PdfHistoryError,
            ValueError,
            RuntimeError,
            pymupdf.mupdf.FzErrorBase,
        ) as error:
            raise TextEditError(f"无法安全写入文字：{error}") from error
    return EditResult(tuple(region), len(selected), len(expected))


def replace_block(
    document: PdfDocument, page_no: int, block: TextBlock, runs: Sequence[PositionedRun]
) -> EditResult:
    """Truly remove a text block and replace it with explicitly positioned runs."""
    return _edit(document, page_no, "编辑文字", block, runs, delta=None)


def delete_block(document: PdfDocument, page_no: int, block: TextBlock) -> EditResult:
    """Remove the selected original glyphs while preserving other content."""
    return _edit(document, page_no, "删除文字", block, (), delta=None)


def add_text(document: PdfDocument, page_no: int, runs: Sequence[PositionedRun]) -> EditResult:
    """Add positioned text without altering any original text objects."""
    if not runs:
        raise TextEditError("请输入要添加的文字")
    return _edit(document, page_no, "新增文字", None, runs, delta=None)


def rewrite_block(document: PdfDocument, page_no: int, block: TextBlock) -> EditResult:
    """Redact and reinsert original glyphs at their exact original coordinates."""
    return _edit(document, page_no, "同文回写", block, (), delta=(0.0, 0.0))


def move_block(
    document: PdfDocument, page_no: int, block: TextBlock, dx: float, dy: float
) -> EditResult:
    """Move original glyphs by a displacement in displayed page points."""
    if not isfinite(dx) or not isfinite(dy) or (dx == 0 and dy == 0):
        raise TextEditError("请输入有效的文字移动距离")
    return _edit(document, page_no, "移动文字", block, (), delta=(dx, dy))


def layout_block_text(
    document: PdfDocument,
    page_no: int,
    block: TextBlock,
    text: str,
    resolver: FontResolver | None = None,
) -> tuple[PositionedRun, ...]:
    """Lay out replacement text using the original paragraph width and style hint."""
    block = _checked_block(document, page_no, block)
    span = block.lines[0].spans[0]
    match = FontRequest(
        span.font_name,
        bool(span.flags & pymupdf.TEXT_FONT_BOLD),
        bool(span.flags & pymupdf.TEXT_FONT_ITALIC),
        span.font_xref or None,
    )
    try:
        resolved = (resolver or FontResolver()).resolve(
            text, match, document=document, page_index=page_no
        )
        styled = [
            StyledText(
                run.text,
                RunStyle(run.face, span.size, span.color, run.synthetic_bold, run.synthetic_italic),
            )
            for run in resolved
        ]
        return layout_paragraphs(
            [styled],
            block.bbox,
            block.align,
            block.line_pitch,
            first_baseline=block.lines[0].baseline,
        )
    except (FontResolutionError, ValueError) as error:
        raise TextEditError(str(error)) from error
