"""Parse and describe page drawing instructions without modifying the PDF."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from typing import cast
from warnings import catch_warnings, simplefilter

import pikepdf
import pymupdf

from frpdf.core.geometry import (
    IDENTITY_MATRIX,
    Matrix6,
    Rect,
    concat_matrix,
    transform_point,
    transform_rect,
)

type Instruction = pikepdf.ContentStreamInstruction | pikepdf.ContentStreamInlineImage

_UNIT_RECT = (0.0, 0.0, 1.0, 1.0)
_PATH_ARGS = {"m": 2, "l": 2, "c": 6, "v": 4, "y": 4, "h": 0, "re": 4}
_PATH_PAINTS = frozenset({"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"})
_TEXT_PAINTS = frozenset({"Tj", "TJ", "'", '"'})


class ContentStreamError(ValueError):
    """A page stream cannot be reliably parsed or serialized."""


class PaintKind(StrEnum):
    """The kind of one top-level paint occurrence."""

    IMAGE = "image"
    INLINE_IMAGE = "inline_image"
    FORM = "form"
    PATH = "path"
    UNKNOWN_XOBJECT = "unknown_xobject"


@dataclass(frozen=True, slots=True)
class XObjectResource:
    """A top-level named resource with native Form coordinates when applicable."""

    xref: int
    kind: PaintKind
    bbox: Rect | None = None
    matrix: Matrix6 = IDENTITY_MATRIX


@dataclass(frozen=True, slots=True)
class Clip:
    """A clipping instruction range and its scope, in native PDF coordinates."""

    start: int
    stop: int
    operator: str
    bbox: Rect | None
    scope_start: int | None
    rectangular: bool = False


@dataclass(frozen=True, slots=True)
class PaintObject:
    """One paint occurrence with a half-open instruction range and geometric bounds."""

    kind: PaintKind
    start: int
    stop: int
    ctm: Matrix6
    bbox: Rect | None
    clips: tuple[Clip, ...] = ()
    scope_starts: tuple[int, ...] = ()
    name: str | None = None
    xref: int | None = None
    interleaved: bool = False


@dataclass(frozen=True, slots=True)
class GraphicsScope:
    """A balanced q through Q instruction range and its entering transform."""

    start: int
    stop: int
    ctm: Matrix6


@dataclass(frozen=True, slots=True)
class ParsedStream:
    """Instructions, selectable paint candidates and other scope dependencies."""

    instructions: tuple[Instruction, ...]
    objects: tuple[PaintObject, ...]
    clips: tuple[Clip, ...]
    scopes: tuple[GraphicsScope, ...]
    other_paints: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _State:
    ctm: Matrix6 = IDENTITY_MATRIX
    clips: tuple[Clip, ...] = ()
    text_mode: int = 0


@dataclass(slots=True)
class _Path:
    start: int
    ctm: Matrix6
    bbox: Rect | None = None
    rectangular: bool = False
    interleaved: bool = False
    clip_rule: str | None = None

    def add(self, op: str, values: tuple[float, ...], ctm: Matrix6) -> None:
        # A single axis-aligned re is safe to represent by its box. A curved or
        # compound path has a conservative box from its transformed control points.
        if op == "re":
            x, y, width, height = values
            area = transform_rect((x, y, x + width, y + height), ctm)
            a, b, c, d, _, _ = ctm
            aligned = (b == 0 and c == 0) or (a == 0 and d == 0)
            self.rectangular = (
                self.bbox is None
                and not self.interleaved
                and aligned
                and area[0] < area[2]
                and area[1] < area[3]
            )
        else:
            self.rectangular = False
            if not values:
                return
            points = [
                transform_point((x, y), ctm) for x, y in zip(values[::2], values[1::2], strict=True)
            ]
            xs, ys = zip(*points, strict=True)
            area = (min(xs), min(ys), max(xs), max(ys))
        if self.bbox is not None:
            x0, y0, x1, y1 = self.bbox
            area = (min(x0, area[0]), min(y0, area[1]), max(x1, area[2]), max(y1, area[3]))
        if not all(isfinite(value) for value in area):
            raise ContentStreamError("绘制路径坐标超出有效范围")
        self.bbox = area


def _numbers(instruction: Instruction, count: int) -> tuple[float, ...]:
    operands = instruction.operands
    if len(operands) != count or any(
        type(value) not in (int, float, Decimal) for value in operands
    ):
        raise ContentStreamError(f"{instruction.operator} 的操作数无效")
    values = tuple(float(value) for value in operands)
    if not all(isfinite(value) for value in values):
        raise ContentStreamError(f"{instruction.operator} 的操作数超出有效范围")
    return values


def _shows_glyphs(instruction: Instruction, operator: str) -> bool:
    operands = instruction.operands
    if operator == "TJ" and len(operands) == 1 and isinstance(operands[0], pikepdf.Array):
        if all(isinstance(item, (pikepdf.String, int, Decimal)) for item in operands[0]):
            return any(isinstance(item, pikepdf.String) and bytes(item) for item in operands[0])
    count = 3 if operator == '"' else 1
    if (
        operator != "TJ"
        and len(operands) == count
        and isinstance(operands[-1], pikepdf.String)
        and all(type(value) in (int, float, Decimal) and isfinite(value) for value in operands[:-1])
    ):
        return bool(bytes(operands[-1]))
    raise ContentStreamError("文字绘制指令无效，无法确认裁剪")


def _xobject(
    instruction: Instruction,
    index: int,
    state: _State,
    active_scopes: tuple[int, ...],
    resources: Mapping[str, XObjectResource],
) -> PaintObject:
    name = None
    xref = None
    placement = state.ctm
    if isinstance(instruction, pikepdf.ContentStreamInlineImage):
        kind, bounds = PaintKind.INLINE_IMAGE, _UNIT_RECT
    else:
        operands = instruction.operands
        if len(operands) != 1 or not isinstance(operands[0], pikepdf.Name):
            raise ContentStreamError("Do 缺少有效的资源名称")
        try:
            name = str(operands[0])[1:]
        except UnicodeDecodeError:
            # PDF resource names are byte strings. Keep unusual byte encodings
            # serializable without matching them to a different decoded name.
            name = operands[0].unparse().decode("ascii", errors="backslashreplace")[1:]
            resource = None
        else:
            resource = resources.get(name)
        kind, bounds = PaintKind.UNKNOWN_XOBJECT, None
        if resource is not None:
            kind, xref = resource.kind, resource.xref
            if kind == PaintKind.IMAGE:
                bounds = _UNIT_RECT
            elif kind == PaintKind.FORM:
                bounds = resource.bbox
                placement = concat_matrix(resource.matrix, state.ctm)
    bbox = transform_rect(bounds, placement) if bounds is not None else None
    if bbox is not None and not all(isfinite(value) for value in bbox):
        raise ContentStreamError("对象坐标超出有效范围")
    return PaintObject(
        kind, index, index + 1, state.ctm, bbox, state.clips, active_scopes, name, xref
    )


def _inspect(
    instructions: tuple[Instruction, ...], resources: Mapping[str, XObjectResource]
) -> ParsedStream:
    state = _State()
    stack: list[tuple[int, _State]] = []
    objects: list[PaintObject] = []
    clips: list[Clip] = []
    scopes: list[GraphicsScope] = []
    other_paints: list[int] = []
    path: _Path | None = None
    text_start: int | None = None
    text_clips = False

    def apply_clip(clip: Clip) -> None:
        nonlocal state
        clips.append(clip)
        state = replace(state, clips=(*state.clips, clip))

    for index, instruction in enumerate(instructions):
        op = str(instruction.operator)
        terminal = op == "n" or op in _PATH_PAINTS
        if terminal or op in ("q", "Q", "BT", "ET", "W", "W*"):
            _numbers(instruction, 0)
        if path is not None and op not in _PATH_ARGS and op not in ("W", "W*") and not terminal:
            path.interleaved = True
            path.rectangular = False

        if op == "q":
            stack.append((index, state))
        elif op == "Q":
            if not stack:
                raise ContentStreamError("内容流中 Q 多于 q")
            start, state = stack.pop()
            scopes.append(GraphicsScope(start, index + 1, state.ctm))
        elif op == "cm":
            matrix = cast(Matrix6, _numbers(instruction, 6))
            ctm = concat_matrix(matrix, state.ctm)
            if not all(isfinite(value) for value in ctm):
                raise ContentStreamError("对象变换超出有效范围")
            state = replace(state, ctm=ctm)
        elif op == "Tr":
            (mode,) = _numbers(instruction, 1)
            if mode not in range(8):
                raise ContentStreamError("文字渲染模式无效，无法确认裁剪")
            state = replace(state, text_mode=int(mode))
        elif op == "BT":
            if text_start is not None:
                raise ContentStreamError("内容流中的文字对象嵌套")
            text_start, text_clips = index, False
        elif op == "ET":
            if text_start is None:
                raise ContentStreamError("内容流中 ET 缺少对应的 BT")
            if text_clips:
                apply_clip(Clip(text_start, index + 1, "Tr", None, stack[-1][0] if stack else None))
            text_start = None
        elif op in _TEXT_PAINTS:
            if text_start is None:
                raise ContentStreamError("文字绘制不在 BT 和 ET 之间")
            if _shows_glyphs(instruction, op):
                other_paints.append(index)
                text_clips = text_clips or state.text_mode >= 4
        elif op in _PATH_ARGS:
            if path is None:
                if op not in ("m", "re"):
                    raise ContentStreamError("绘制路径缺少起点")
                path = _Path(index, state.ctm)
            if path.clip_rule is not None:
                raise ContentStreamError("裁剪指令之后的路径结构不明确")
            path.add(op, _numbers(instruction, _PATH_ARGS[op]), state.ctm)
        elif op in ("W", "W*"):
            if path is None or path.clip_rule is not None:
                raise ContentStreamError("裁剪指令缺少唯一的绘制路径")
            path.clip_rule = op
        elif terminal:
            if path is not None:
                active_scopes = tuple(start for start, _ in stack)
                if path.clip_rule is not None:
                    apply_clip(
                        Clip(
                            path.start,
                            index + 1,
                            path.clip_rule,
                            path.bbox,
                            active_scopes[-1] if active_scopes else None,
                            path.rectangular,
                        )
                    )
                    if op != "n":
                        other_paints.append(index)
                elif op != "n":
                    objects.append(
                        PaintObject(
                            PaintKind.PATH,
                            path.start,
                            index + 1,
                            path.ctm,
                            path.bbox,
                            state.clips,
                            active_scopes,
                            interleaved=path.interleaved,
                        )
                    )
                path = None
        elif op in ("Do", "INLINE IMAGE"):
            objects.append(
                _xobject(instruction, index, state, tuple(start for start, _ in stack), resources)
            )
        elif op == "sh":
            other_paints.append(index)
        elif op in ("BI", "ID", "EI"):
            raise ContentStreamError("内联图片没有被完整解析")

    if stack:
        raise ContentStreamError("内容流中的 q 未闭合")
    if text_start is not None or path is not None:
        raise ContentStreamError("内容流中存在未闭合的文字或路径")
    return ParsedStream(
        instructions,
        tuple(objects),
        tuple(clips),
        tuple(sorted(scopes, key=lambda scope: scope.start)),
        tuple(other_paints),
    )


def parse_content_stream(
    data: bytes, resources: Mapping[str, XObjectResource] | None = None
) -> ParsedStream:
    """Parse joined PDF stream bytes and describe top-level drawing occurrences."""
    try:
        with pikepdf.Pdf.new() as scratch, catch_warnings(record=True) as warnings:
            simplefilter("always")
            instructions = tuple(pikepdf.parse_content_stream(pikepdf.Stream(scratch, data)))
            if warnings or scratch.get_warnings():
                raise ContentStreamError("PDF 内容流不完整，无法安全解析")
        return _inspect(instructions, resources or {})
    except pikepdf.PdfError as error:
        raise ContentStreamError("无法解析 PDF 内容流") from error


def _form_geometry(pdf: pymupdf.mupdf.PdfDocument, xref: int) -> tuple[Rect | None, Matrix6]:
    form = pdf.pdf_load_object(xref)
    bbox = form.pdf_dict_gets("BBox")
    matrix = form.pdf_dict_gets("Matrix")
    bound_values = _pdf_array(bbox, 4)
    matrix_values = IDENTITY_MATRIX if matrix.pdf_is_null() else _pdf_array(matrix, 6)
    if bound_values is None or matrix_values is None:
        return None, IDENTITY_MATRIX
    x0, y0, x1, y1 = bound_values
    return (
        (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
        cast(Matrix6, matrix_values),
    )


def _pdf_array(value: pymupdf.mupdf.PdfObj, count: int) -> tuple[float, ...] | None:
    if not value.pdf_is_array() or value.pdf_array_len() != count:
        return None
    entries = [value.pdf_array_get(index) for index in range(count)]
    if not all(item.pdf_is_number() for item in entries):
        return None
    numbers = tuple(item.pdf_to_real() for item in entries)
    return numbers if all(isfinite(number) for number in numbers) else None


def parse_page_contents(page: pymupdf.Page) -> ParsedStream:
    """Read a single page's joined stream and top-level image or Form resources."""
    try:
        resources = {
            image[7]: XObjectResource(image[0], PaintKind.IMAGE)
            for image in page.get_images(full=True)
            if image[-1] == 0
        }
        forms = [(xref, name) for xref, name, invoker, _ in page.get_xobjects() if invoker == 0]
        if forms:
            pdf = pymupdf.mupdf.pdf_document_from_fz_document(page.parent.this)
            for xref, name in forms:
                bbox, matrix = _form_geometry(pdf, xref)
                resources[name] = XObjectResource(xref, PaintKind.FORM, bbox, matrix)
        return parse_content_stream(page.read_contents(), resources)
    except (RuntimeError, UnicodeDecodeError, pymupdf.mupdf.FzErrorBase) as error:
        raise ContentStreamError("无法读取页面绘制指令或资源") from error


def serialize_content_stream(instructions: Iterable[Instruction]) -> bytes:
    """Serialize instructions, preserving inline images and unknown operators."""
    try:
        return pikepdf.unparse_content_stream(tuple(instructions))
    except (pikepdf.PdfError, TypeError, ValueError) as error:
        raise ContentStreamError("无法序列化 PDF 内容流") from error
