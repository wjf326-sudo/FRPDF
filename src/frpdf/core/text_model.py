"""Character geometry, paragraph reconstruction, and editability for PDF pages."""

from __future__ import annotations

import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import pairwise
from statistics import median
from weakref import WeakKeyDictionary

import pymupdf

from frpdf.core.document import PdfDocument
from frpdf.core.geometry import Rect

type Point = tuple[float, float]

_TEXT_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~(
    pymupdf.TEXT_PRESERVE_IMAGES
    | pymupdf.TEXT_PRESERVE_LIGATURES
    | pymupdf.TEXT_MEDIABOX_CLIP
    | pymupdf.TEXT_USE_CID_FOR_UNKNOWN_UNICODE
    | pymupdf.TEXT_USE_GID_FOR_UNKNOWN_UNICODE
)
_CACHED_PAGES = 8
_RECENT_PARAGRAPHS = 8


class Align(StrEnum):
    """Paragraph alignment inferred from visible line bounds."""

    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"
    JUSTIFY = "justify"


@dataclass(frozen=True, slots=True)
class TextChar:
    """A decoded character with page display coordinates."""

    text: str
    origin: Point
    bbox: Rect
    synthetic: bool


@dataclass(frozen=True, slots=True)
class TextSpan:
    """Characters that share the same PDF text style."""

    chars: tuple[TextChar, ...]
    font_name: str
    font_xref: int
    size: float
    color: int
    flags: int
    alpha: int
    origin: Point
    bbox: Rect

    @property
    def text(self) -> str:
        """Return all decoded characters including inferred word spaces."""
        return "".join(char.text for char in self.chars)


@dataclass(frozen=True, slots=True)
class TextLine:
    """An extracted line in displayed page coordinates."""

    bbox: Rect
    direction: Point
    spans: tuple[TextSpan, ...]
    baseline: float
    reason: str | None

    @property
    def text(self) -> str:
        """Return the text of the line in extraction order."""
        return "".join(span.text for span in self.spans)


@dataclass(frozen=True, slots=True)
class TextBlock:
    """A page-local editable paragraph or a read-only text region."""

    id: str
    page_no: int
    revision: int
    bbox: Rect
    lines: tuple[TextLine, ...]
    align: Align
    line_pitch: float
    reason: str | None

    @property
    def text(self) -> str:
        """Join logical lines without discarding the original word spaces."""
        return "\n".join(line.text for line in self.lines)

    @property
    def editable(self) -> bool:
        """Whether this block can be offered for an attempted edit."""
        return self.reason is None


@dataclass(frozen=True, slots=True)
class _TextPage:
    blocks: tuple[TextBlock, ...]
    reason: str | None


@dataclass(slots=True)
class _ModelCache:
    revision: int
    pages: OrderedDict[int, _TextPage]


_cache: WeakKeyDictionary[PdfDocument, _ModelCache] = WeakKeyDictionary()


def _font_name(name: str) -> str:
    return "".join(char for char in re.sub(r"^[A-Z]{6}\+", "", name).casefold() if char.isalnum())


def _glyph_location(origin: Point) -> tuple[float, float]:
    return round(origin[0], 2), round(origin[1], 2)


def _paragraph_size(line: TextLine) -> float:
    return line.spans[0].size


def _bounds(lines: list[TextLine]) -> Rect:
    rect = pymupdf.Rect()
    for line in lines:
        rect |= pymupdf.Rect(line.bbox)
    return tuple(rect)


def _has_stretched_spaces(line: TextLine) -> bool:
    return any(
        char.text in {" ", "\xa0"}
        and max(char.bbox[2] - char.bbox[0], following.origin[0] - char.origin[0])
        > span.size * 0.36
        for span in line.spans
        for char, following in pairwise(span.chars[1:])
    )


def _alignment(lines: list[TextLine]) -> Align:
    if len(lines) < 2:
        return Align.LEFT
    tolerance = max(0.9, _paragraph_size(lines[0]) * 0.20)
    left = [line.bbox[0] for line in lines]
    right = [line.bbox[2] for line in lines]
    middle = [(a + b) / 2 for a, b in zip(left, right, strict=True)]
    left_aligned = max(left) - min(left) <= tolerance
    if left_aligned:
        if (
            len(lines) >= 3
            and max(right[:-1]) - min(right[:-1]) <= tolerance
            and right[-1] < min(right[:-1]) - tolerance
            and any(_has_stretched_spaces(line) for line in lines[:-1])
        ):
            return Align.JUSTIFY
        return Align.LEFT
    if max(right) - min(right) <= tolerance:
        return Align.RIGHT
    if max(middle) - min(middle) <= tolerance:
        return Align.CENTER
    return Align.LEFT


def _continues(lines: list[TextLine], candidate: TextLine, same_block: bool) -> bool:
    previous = lines[-1]
    if (
        previous.reason != candidate.reason
        or abs(previous.direction[1]) > 0.001
        or abs(candidate.direction[1]) > 0.001
        or min(previous.direction[0], candidate.direction[0]) < 0.999
    ):
        return False
    size = _paragraph_size(previous)
    gap = candidate.baseline - previous.baseline
    height = previous.bbox[3] - previous.bbox[1]
    if abs(size - _paragraph_size(candidate)) > 0.25 or not 0.5 * size <= gap <= 1.5 * height:
        return False
    if not same_block and (
        gap > height * 1.45 or previous.spans[0].font_name != candidate.spans[0].font_name
    ):
        return False
    if len(lines) > 1 and abs(gap - (previous.baseline - lines[-2].baseline)) > size * 0.35:
        return False
    left_a, _, right_a, _ = previous.bbox
    left_b, _, right_b, _ = candidate.bbox
    overlap = min(right_a, right_b) - max(left_a, left_b)
    if overlap < 0.5 * min(right_a - left_a, right_b - left_b):
        return False
    return (
        abs(left_a - left_b) <= size * 0.55
        or abs(right_a - right_b) <= size * 0.2
        or abs((left_a + right_a) - (left_b + right_b)) <= size * 0.4
    )


def _trace_constraints(page: pymupdf.Page) -> tuple[set[Point], set[Point]]:
    """Find hidden glyphs and glyphs overpainted by an image later on the page."""
    hidden: set[Point] = set()
    occluded: set[Point] = set()
    layer = page.get_bboxlog()
    images = [
        (index, pymupdf.Rect(box))
        for index, (kind, box) in enumerate(layer)
        if kind == "fill-image"
    ]
    for trace in page.get_texttrace():
        if trace["type"] == 3 or trace["opacity"] <= 0:
            hidden.update(_glyph_location(origin) for _, _, origin, _ in trace["chars"])
            continue
        following = [
            box
            for index, box in images
            if index > trace["seqno"] and box.intersects(pymupdf.Rect(trace["bbox"]))
        ]
        if following:
            occluded.update(
                _glyph_location(origin)
                for _, _, origin, box in trace["chars"]
                if any(image.contains(pymupdf.Rect(box)) for image in following)
            )
    return hidden, occluded


def _read_line(
    raw: dict,
    bounds: pymupdf.Rect,
    font_xrefs: dict[str, set[int]],
    type3: set[str],
    hidden: set[Point],
    occluded: set[Point],
    page_reason: str | None,
) -> TextLine | None:
    box = pymupdf.Rect(raw["bbox"])
    if not box.intersects(bounds):
        return None
    spans = []
    reason = page_reason
    direction = tuple(raw["dir"])
    if raw["wmode"] or abs(direction[1]) > 0.001 or direction[0] < 0.999:
        reason = reason or "竖排或旋转文字"
    if not (bounds + (-0.5, -0.5, 0.5, 0.5)).contains(box):
        reason = reason or "文字跨越裁剪边界"
    for span in raw["spans"]:
        chars = tuple(
            TextChar(
                char["c"], tuple(char["origin"]), tuple(char["bbox"]), bool(char.get("synthetic"))
            )
            for char in span["chars"]
        )
        if not chars:
            continue
        font_name = span["font"]
        key = _font_name(font_name)
        xrefs = font_xrefs.get(key, set())
        xref = next(iter(xrefs)) if len(xrefs) == 1 else 0
        alpha = span.get("alpha", 255)
        if key in type3:
            reason = reason or "Type3 字体"
        if alpha != 255 or any(_glyph_location(char.origin) in hidden for char in chars):
            reason = reason or "不可见或透明文字"
        if any(
            char.text == "\ufffd" or unicodedata.category(char.text) in {"Co", "Cs"}
            for char in chars
        ):
            reason = reason or "文字编码缺失"
        if span.get("bidi", 0) % 2:
            reason = reason or "从右向左的文字"
        if any(_glyph_location(char.origin) in occluded for char in chars if char.text.strip()):
            reason = reason or "文字被后绘制的图片覆盖"
        spans.append(
            TextSpan(
                chars,
                font_name,
                xref,
                span["size"],
                span["color"],
                span["flags"],
                alpha,
                tuple(span["origin"]),
                tuple(span["bbox"]),
            )
        )
    if not spans or not any(span.text.strip() for span in spans):
        return None
    return TextLine(tuple(box), direction, tuple(spans), spans[0].origin[1], reason)


def _build_model(
    page: pymupdf.Page, revision: int, document_reason: str | None = None
) -> _TextPage:
    bounds = page.rect
    reason = document_reason
    if reason is None and any(page.annots(types=[pymupdf.PDF_ANNOT_REDACT]) or ()):
        reason = "页面已有待执行的涂销标记"
    if page.rotation:
        reason = reason or "页面已旋转，暂不支持编辑"
        textpage = pymupdf.TextPage(page.get_displaylist(annots=0).get_textpage(_TEXT_FLAGS))
        hidden, occluded = set(), set()
    else:
        textpage = page.get_textpage(clip=pymupdf.INFINITE_RECT(), flags=_TEXT_FLAGS)
        hidden, occluded = _trace_constraints(page)
    font_xrefs: dict[str, set[int]] = {}
    type3: set[str] = set()
    for xref, extension, kind, name, *_ in page.get_fonts(full=True):
        key = _font_name(name)
        if kind == "Type3":
            type3.add(key)
        if extension not in {"n/a", ""}:
            font_xrefs.setdefault(key, set()).add(xref)

    groups: list[tuple[int, int, list[TextLine]]] = []
    for block_index, raw in enumerate(textpage.extractRAWDICT()["blocks"], 1):
        group_index = 0
        for entry in raw.get("lines", ()):
            line = _read_line(entry, bounds, font_xrefs, type3, hidden, occluded, reason)
            if line is None:
                continue
            # Some generators interleave text draws from columns in the same block.
            continuation = next(
                (
                    previous
                    for raw_index, _, previous in reversed(groups[-_RECENT_PARAGRAPHS:])
                    if _continues(previous, line, raw_index == block_index)
                ),
                None,
            )
            if continuation is not None:
                continuation.append(line)
            else:
                group_index += 1
                groups.append((block_index, group_index, [line]))
    blocks = []
    for block_index, group_index, lines in groups:
        pitch = (
            median(b.baseline - a.baseline for a, b in zip(lines[:-1], lines[1:], strict=True))
            if len(lines) > 1
            else max(_paragraph_size(lines[0]) * 1.2, lines[0].bbox[3] - lines[0].bbox[1])
        )
        blocks.append(
            TextBlock(
                f"{block_index}.{group_index}",
                page.number,
                revision,
                _bounds(lines),
                tuple(lines),
                _alignment(lines),
                pitch,
                lines[0].reason,
            )
        )
    if not blocks and reason is None:
        reason = "扫描件或图片页，暂无可编辑文字" if page.get_image_info() else "本页没有可编辑文字"
    return _TextPage(tuple(blocks), reason)


def _page_model(document: PdfDocument, page_no: int) -> _TextPage:
    revision = document.revision(page_no)
    cache = _cache.get(document)
    if cache is None or cache.revision != revision:
        cache = _ModelCache(revision, OrderedDict())
        _cache[document] = cache
    if page_no not in cache.pages:
        reason = _document_edit_reason(document)
        cache.pages[page_no] = _build_model(document._pdf.load_page(page_no), revision, reason)
        if len(cache.pages) > _CACHED_PAGES:
            cache.pages.popitem(last=False)
    cache.pages.move_to_end(page_no)
    return cache.pages[page_no]


def _document_edit_reason(document: PdfDocument) -> str | None:
    if document.is_read_only:
        return "该 PDF 为只读文件，无法修改"
    pdf = document._pdf
    if pdf.xref_get_key(pdf.pdf_catalog(), "AcroForm/XFA")[0] != "null":
        return "XFA 表单 PDF 暂不支持编辑"
    return None


def extract_blocks(document: PdfDocument, page_no: int) -> list[TextBlock]:
    """Return the reconstructed paragraphs in PDF extraction order."""
    return list(_page_model(document, page_no).blocks)


def page_edit_reason(document: PdfDocument, page_no: int) -> str | None:
    """Explain page-wide restrictions, including scans with no text blocks."""
    return _page_model(document, page_no).reason


def block_at(document: PdfDocument, page_no: int, point: Point) -> TextBlock | None:
    """Find the closest text line at a displayed page point, including read-only text."""
    x, y = point
    hits = [
        (abs(line.baseline - y), (line.bbox[2] - line.bbox[0]), index, block)
        for index, block in enumerate(_page_model(document, page_no).blocks)
        for line in block.lines
        if line.bbox[0] <= x <= line.bbox[2] and line.bbox[1] <= y <= line.bbox[3]
    ]
    return min(hits, key=lambda hit: hit[:3])[-1] if hits else None


def _mark_block_read_only(document: PdfDocument, block: TextBlock, reason: str) -> None:
    """Cache a verified edit failure until the next change to this document."""
    model = _page_model(document, block.page_no)
    if document.revision(block.page_no) == block.revision:
        blocks = tuple(
            replace(current, reason=reason) if current.id == block.id else current
            for current in model.blocks
        )
        _cache[document].pages[block.page_no] = replace(model, blocks=blocks)
