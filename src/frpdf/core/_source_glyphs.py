"""从 PDF 绘制设备取得单个原字形的编码、变换与画笔，供同文回写。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite
from typing import Protocol

import pymupdf as pdf

from frpdf.core._text_stream import bind_source_fonts, new_stream
from frpdf.core.geometry import display_to_pdf_matrix, pdf_translation_for_display_delta

mu = pdf.mupdf
type Point = tuple[float, float]
type Key = tuple[str, float, float]
_BMP_CMAPS = frozenset({"UniGB-UCS2-H", "UniGB-UTF16-H", "UniCNS-UCS2-H", "UniCNS-UTF16-H"})
_MAX_CLIP_COMMANDS = 128


class _SourceGlyph(Protocol):
    @property
    def char(self) -> str: ...

    @property
    def start(self) -> Point: ...


def _key(char: str, x: float, y: float) -> Key:
    return char, round(x, 3), round(y, 3)


def _numbers(values: Iterable[float]) -> str:
    # PDF 数字语法没有指数记法。保留单精度矩阵的有效小数位。
    return " ".join(f"{v:.10f}".rstrip("0").rstrip(".") or "0" for v in values)


class _ClipWalker(mu.FzPathWalker2):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[tuple[str, tuple[float, ...]]] = []
        for operation in (
            "moveto",
            "lineto",
            "curveto",
            "closepath",
            "quadto",
            "curvetov",
            "curvetoy",
            "rectto",
        ):
            getattr(self, f"use_virtual_{operation}")()

    def _append(self, operator: str, *points: float) -> None:
        if len(self.commands) <= _MAX_CLIP_COMMANDS:
            self.commands.append((operator, points))

    def moveto(self, ctx: object, x: float, y: float) -> None:
        self._append("m", x, y)

    def lineto(self, ctx: object, x: float, y: float) -> None:
        self._append("l", x, y)

    def curveto(self, ctx: object, *points: float) -> None:
        self._append("c", *points)

    def closepath(self, ctx: object) -> None:
        self._append("h")

    def _unsupported(self, ctx: object, *points: float) -> None:
        self._append("?")

    quadto = curvetov = curvetoy = rectto = _unsupported


def _closed_clip_path(path: object, to_pdf: pdf.Matrix, even_odd: int) -> str | None:
    walker = _ClipWalker()
    mu.fz_walk_path(mu.FzPath(mu.ll_fz_keep_path(path)), walker, walker.m_internal)
    operators = [name for name, _ in walker.commands]
    if (
        not 4 <= len(operators) <= _MAX_CLIP_COMMANDS
        or operators[0] != "m"
        or operators[-1] != "h"
        or not set(operators[1:-1]) <= {"l", "c"}
        or "c" not in operators
    ):
        return None
    commands = []
    for op, points in walker.commands:
        transformed = tuple(
            coordinate
            for x, y in zip(points[::2], points[1::2], strict=True)
            for coordinate in pdf.Point(x, y) * to_pdf
        )
        if not all(map(isfinite, transformed)):
            return None
        commands.append(f"{_numbers(transformed)} {op}" if transformed else op)
    commands.append("W* n" if even_odd else "W n")
    return "\n".join(commands)


@dataclass(frozen=True)
class _Font:
    xref: int
    kind: str
    encoding: str

    def code(self, cid: int, char: str) -> bytes | None:
        # 设备给出的 cid 已经过 PDF 的 Encoding CMap。仅反转能证明可逆的映射。
        if self.kind == "Type0" and self.encoding == "Identity-H" and 0 <= cid <= 65535:
            return cid.to_bytes(2, "big")
        if self.kind in ("Type1", "TrueType") and self.encoding == "WinAnsiEncoding":
            if 0 <= cid <= 255 and bytes([cid]).decode("cp1252", errors="replace") == char:
                return bytes([cid])
        return None


@dataclass(frozen=True)
class _Paint:
    xref: int
    code: bytes
    gid: int
    ctm: tuple[float, ...]
    matrix: tuple[float, ...]
    clip: tuple[float, ...]
    clip_path: str | None
    color: str
    pen: str | None
    operation: int
    text_id: int
    ordinal: int


@dataclass
class SourceIndex:
    """仅含值类型的源页绘制记录。可在同一原件的多个内存副本间复用。"""

    paints: dict[Key, list[_Paint | None]]


@dataclass
class SourceRun:
    """目标段落经一一核对的独立字形及可选的第二层描边。"""

    paints: list[tuple[_Paint, _Paint | None]]

    @property
    def has_nonrectangular_clip(self) -> bool:
        """Return whether replay depends on keeping the original clipping path in place."""
        return any(first.clip_path is not None for first, _ in self.paints)


class _GlyphDevice(mu.FzDevice2):
    def __init__(self, page: pdf.Page) -> None:
        super().__init__()
        self.to_pdf = display_to_pdf_matrix(page)
        self.clips: list[pdf.Rect | None] = [pdf.Rect(page.rect)]
        self.closed_clip: tuple[int, str] | None = None
        self.mask_depths: list[int] = []
        self.fonts = {
            _Font(xref, kind, encoding)
            for xref, _, kind, _, _, encoding, _ in page.get_fonts(full=True)
            if xref > 0
            and (
                (kind == "Type0" and (encoding == "Identity-H" or encoding in _BMP_CMAPS))
                or (kind in ("Type1", "TrueType") and encoding == "WinAnsiEncoding")
            )
        }
        self.document = mu.pdf_document_from_fz_document(page.parent.this)
        self.verified: dict[tuple[str, int], _Font | None] = {}
        self.cmap_codes: dict[tuple[_Font, int, int, int], bytes | None] = {}
        self.paints: dict[Key, list[_Paint | None]] = defaultdict(list)
        self.unsafe = False
        self.operation = 0
        self.use_virtual_fill_text()
        self.use_virtual_stroke_text()
        self.use_virtual_clip_path()
        self.use_virtual_clip_stroke_path()
        self.use_virtual_clip_text()
        self.use_virtual_clip_stroke_text()
        self.use_virtual_clip_image_mask()
        self.use_virtual_pop_clip()
        self.use_virtual_begin_group()
        self.use_virtual_begin_layer()
        self.use_virtual_begin_mask()
        self.use_virtual_end_mask()
        self.use_virtual_begin_tile()

    def begin_group(
        self,
        ctx: object,
        area: object,
        cs: object,
        isolated: int,
        knockout: int,
        blend: int,
        alpha: float,
    ) -> None:
        if knockout or blend != mu.FZ_BLEND_NORMAL or alpha != 1:
            self.unsafe = True

    def _unsupported_page(self, *args: object) -> None:
        self.unsafe = True

    begin_layer = _unsupported_page

    def begin_mask(
        self,
        ctx: object,
        area: object,
        luminosity: int,
        cs: object,
        background: object,
        params: object,
    ) -> None:
        self.mask_depths.append(len(self.clips))

    def end_mask(self, ctx: object, transfer: object) -> None:
        if not self.mask_depths or self.mask_depths.pop() != len(self.clips):
            self.unsafe = True
            return
        # Ending mask construction installs a complex clip until pop_clip.
        self.clips.append(None)

    def begin_tile(self, *args: object) -> int:
        self.unsafe = True
        return 0

    def clip_path(
        self, ctx: object, path: object, even_odd: int, ctm: object, scissor: object
    ) -> None:
        previous = self.clips[-1]
        if previous is not None and mu.ll_fz_path_is_rect(path, ctm):
            bounds = mu.ll_fz_bound_path(path, None, ctm)
            rect = pdf.Rect(bounds.x0, bounds.y0, bounds.x1, bounds.y1)
            self.clips.append(previous & rect)
            return
        if (
            previous is not None
            and not self.closed_clip
            and not self.mask_depths
            and not self.unsafe
        ):
            device = pdf.Matrix(ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f)
            clip = _closed_clip_path(path, device * self.to_pdf, even_odd)
            if clip is not None:
                self.clips.append(previous)
                self.closed_clip = len(self.clips), clip
                return
        self.clips.append(None)

    def _unsupported_clip(self, *args: object) -> None:
        self.clips.append(None)

    clip_text = clip_stroke_text = clip_stroke_path = clip_image_mask = _unsupported_clip

    def pop_clip(self, ctx: object) -> None:
        floor = self.mask_depths[-1] if self.mask_depths else 1
        if len(self.clips) > floor:
            if self.closed_clip and self.closed_clip[0] == len(self.clips):
                self.closed_clip = None
            self.clips.pop()
        else:
            self.unsafe = True

    def fill_text(
        self,
        ctx: object,
        text: object,
        ctm: object,
        cs: object,
        values: object,
        alpha: float,
        params: object,
    ) -> None:
        self._capture(text, ctm, cs, values, alpha, None)

    def _load_font(self, candidate: _Font) -> mu.pdf_font_desc:
        entry = mu.ll_pdf_get_xref_entry_no_change(self.document.m_internal, candidate.xref)
        generation = 0 if entry.type == "o" else entry.gen
        ref = mu.pdf_new_indirect(self.document, candidate.xref, generation)
        return mu.ll_pdf_load_font(self.document.m_internal, None, ref.m_internal)

    def _font_address(self, candidate: _Font) -> int | None:
        try:
            desc = self._load_font(candidate)
            try:
                return int(desc.font.this)
            finally:
                mu.ll_pdf_drop_font(desc)
        except (mu.FzErrorBase, ValueError):
            return None

    def _source_font(self, native_font: object) -> _Font | None:
        # A PDF BaseFont name can differ from the loaded face, even after
        # removing a subset prefix. Require a unique loaded font identity.
        address = int(native_font.this)
        key = mu.ll_fz_font_name(native_font), address
        if key not in self.verified:
            matches = [
                candidate for candidate in self.fonts if self._font_address(candidate) == address
            ]
            self.verified[key] = matches[0] if len(matches) == 1 else None
        return self.verified[key]

    def _verified_cmap_code(self, font: _Font, codepoint: int, cid: int, gid: int) -> bytes | None:
        try:
            desc = self._load_font(font)
            try:
                # Use the known UCS-2/UTF-16 byte code only if the live font
                # maps it to the same CID, glyph, and extracted character.
                if (
                    desc.encoding
                    and mu.ll_pdf_lookup_cmap(desc.encoding, codepoint) == cid
                    and mu.ll_pdf_font_cid_to_gid(desc, cid) == gid
                    and (
                        not desc.to_unicode
                        or mu.ll_pdf_lookup_cmap(desc.to_unicode, cid) == codepoint
                    )
                ):
                    return codepoint.to_bytes(2, "big")
            finally:
                mu.ll_pdf_drop_font(desc)
        except (mu.FzErrorBase, ValueError):
            pass
        return None

    def _code(self, font: _Font, cid: int, gid: int, char: str) -> bytes | None:
        if font.kind != "Type0" or font.encoding not in _BMP_CMAPS:
            return font.code(cid, char)
        codepoint = ord(char)
        if not 0 < codepoint <= 0xFFFF or 0xD800 <= codepoint <= 0xDFFF or cid < 0:
            return None
        key = font, codepoint, cid, gid
        if key not in self.cmap_codes:
            self.cmap_codes[key] = self._verified_cmap_code(*key)
        return self.cmap_codes[key]

    def stroke_text(
        self,
        ctx: object,
        text: object,
        stroke: object,
        ctm: object,
        cs: object,
        values: object,
        alpha: float,
        params: object,
    ) -> None:
        if stroke.start_cap != stroke.end_cap or stroke.dash_cap != stroke.start_cap:
            self.unsafe = True
            return
        dashes = (mu.floats_getitem(stroke.dash_list, i) for i in range(stroke.dash_len))
        pen = (
            f"{_numbers([stroke.linewidth])} w {_numbers([stroke.miterlimit])} M "
            f"{stroke.start_cap} J {stroke.linejoin} j "
            f"[{_numbers(dashes)}] {_numbers([stroke.dash_phase])} d"
        )
        self._capture(text, ctm, cs, values, alpha, pen)

    def _capture(
        self, text: object, ctm: object, cs: object, values: object, alpha: float, pen: str | None
    ) -> None:
        self.operation += 1
        if self.unsafe:
            return
        color_op = {"DeviceGray": "g", "DeviceRGB": "rg", "DeviceCMYK": "k"}.get(
            mu.ll_fz_colorspace_name(cs)
        )
        color = None
        if color_op and alpha == 1 and self.clips[-1] is not None and not self.mask_depths:
            channels = (mu.floats_getitem(values, i) for i in range(mu.ll_fz_colorspace_n(cs)))
            color = _numbers(channels) + " " + (color_op.upper() if pen is not None else color_op)
        device_matrix = pdf.Matrix(ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f)
        pdf_matrix = tuple(device_matrix * self.to_pdf)
        clip = tuple(self.clips[-1] * self.to_pdf) if self.clips[-1] is not None else ()
        head = text.head
        ordinal = 0
        while head:
            span = mu.FzTextSpan(head)
            font = self._source_font(head.font) if color and not head.wmode else None
            trm = head.trm
            for i in range(head.len):
                item = span.items(i)
                ordinal += 1
                if not 0 <= item.ucs <= 0x10FFFF:
                    continue
                char = chr(item.ucs)
                origin = pdf.Point(item.x, item.y) * device_matrix
                code = self._code(font, item.cid, item.gid, char) if font else None
                paint = None
                if font and code and color and item.gid > 0:
                    paint = _Paint(
                        font.xref,
                        code,
                        item.gid,
                        pdf_matrix,
                        (trm.a, trm.b, trm.c, trm.d, item.x, item.y),
                        clip,
                        self.closed_clip[1] if self.closed_clip else None,
                        color,
                        pen,
                        self.operation,
                        int(text.this),
                        ordinal,
                    )
                self.paints[_key(char, origin.x, origin.y)].append(paint)
            head = head.next


def index_source_glyphs(page: pdf.Page) -> SourceIndex:
    """按原始 Unicode 和页内坐标索引实际绘制的文字，包括 Form 内的字形。"""
    if page.rotation:
        return SourceIndex({})
    device = _GlyphDevice(page)
    try:
        mu.fz_run_page_contents(page.this, device, mu.FzMatrix(), mu.FzCookie())
    finally:
        mu.fz_close_device(device)
    incomplete = bool(device.mask_depths or device.closed_clip or len(device.clips) != 1)
    return SourceIndex({} if device.unsafe or incomplete else dict(device.paints))


def capture_source_glyphs(
    page: pdf.Page, glyphs: Iterable[_SourceGlyph], index: SourceIndex | None = None
) -> SourceRun | None:
    """匹配目标的原始字码、字形及画笔。重叠文字或无法反转的编码由既有路径处理。"""
    source = index if index is not None else index_source_glyphs(page)
    selected = []
    seen = set()
    for glyph in glyphs:
        key = _key(glyph.char, *glyph.start)
        records = source.paints.get(key, [])
        if not records and glyph.char == "\u00a0":
            # Structured text can preserve NBSP while the drawing device
            # reports an ASCII space. Replay the original code, not a new one.
            alternate = " ", key[1], key[2]
            spaces = source.paints.get(alternate, [])
            if len(spaces) == 1 and sum(k[1:] == key[1:] for k in source.paints) == 1:
                key, records = alternate, spaces
        if key in seen or not records or len(records) > 2:
            return None
        seen.add(key)
        first = records[0]
        if first is None:
            return None
        second = None
        if len(records) == 2:
            second = records[1]
            if (
                second is None
                or first.pen is not None
                or second.pen is None
                or first.text_id != second.text_id
                or second.operation != first.operation + 1
                or first.ordinal != second.ordinal
                or first.gid != second.gid
                or first.matrix != second.matrix
                or first.ctm != second.ctm
                or first.clip != second.clip
                or first.clip_path != second.clip_path
                or first.code != second.code
                or first.xref != second.xref
            ):
                return None
        selected.append((first, second))
    selected.sort(key=lambda pair: (pair[0].operation, pair[0].ordinal))
    return SourceRun(selected) if selected else None


def write_source_glyphs(page: pdf.Page, run: SourceRun, *, delta: Point = (0, 0)) -> None:
    """以原字体资源在空出的背景上逐字写入，仅使用已经核对的目标字码。"""
    if any(delta) and run.has_nonrectangular_clip:
        raise RuntimeError("无法移动依赖非矩形裁剪的原文字")
    names = bind_source_fonts(page, {first.xref for first, _ in run.paints})
    translation = (
        _numbers(pdf_translation_for_display_delta(page, delta)) + " cm" if any(delta) else None
    )
    commands = []
    for first, second in run.paints:
        stroke = second if second is not None else (first if first.pen is not None else None)
        mode = 2 if second is not None else int(stroke is not None)
        x0, y0, x1, y1 = first.clip
        commands.append("q")
        if translation is not None:
            commands.append(translation)
        commands.append(_numbers([x0, y0, x1 - x0, y1 - y0]) + " re W n")
        if first.clip_path is not None:
            commands.append(first.clip_path)
        commands.extend([_numbers(first.ctm) + " cm", first.color])
        if stroke is not None:
            commands.extend([stroke.color, stroke.pen])
        commands.append(
            f"BT /{names[first.xref]} 1 Tf {mode} Tr {_numbers(first.matrix)} Tm "
            f"<{first.code.hex()}> Tj ET Q"
        )
    stream = b"q\n" + page.read_contents() + b"\nQ\n" + "\n".join(commands).encode("ascii")
    page.set_contents(new_stream(page.parent, stream))
