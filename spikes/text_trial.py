"""阶段 0.2/0.3 在一次性文档副本中删除、排版、写入并重新提取。"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from math import floor
from pathlib import Path

import pymupdf as pdf
from PIL import Image, ImageChops

from frpdf.core.geometry import full_page_for_text as _full_page

from .source_glyphs import SourceIndex, capture_source_glyphs, write_source_glyphs
from .stroke_redaction import UnsupportedStroke, apply_text_redactions
from .trial_fonts import Face, resolve_char
from .trial_stream import new_stream

FLAGS = (pdf.TEXTFLAGS_RAWDICT | pdf.TEXT_INHIBIT_SPACES) & ~(
    pdf.TEXT_PRESERVE_IMAGES | pdf.TEXT_PRESERVE_LIGATURES | pdf.TEXT_MEDIABOX_CLIP
)


class TrialFailure(ValueError):
    """带分类的只读原因或安全校验失败。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Style:
    font: str
    size: float
    color: int
    alpha: int


@dataclass(frozen=True)
class Glyph:
    char: str
    start: tuple[float, float]
    box: tuple[float, float, float, float]
    style: Style


@dataclass
class Line:
    glyphs: list[Glyph]
    bbox: pdf.Rect
    reason: str


@dataclass
class Target:
    id: str
    text: str
    bbox: pdf.Rect
    rows: list[Line]
    page_glyphs: list[Glyph]
    reason: str


@dataclass
class Placed:
    char: str
    start: tuple[float, float]
    style: Style
    face: Face


@dataclass
class Outcome:
    bbox: pdf.Rect
    replacement: str
    font_source: str
    lines: int


def _union(rects: Iterator[pdf.Rect]) -> pdf.Rect:
    result = pdf.Rect()
    for rect in rects:
        result |= rect
    return result


def _blocks(page: pdf.Page) -> list[dict]:
    return page.get_text("rawdict", flags=FLAGS, clip=pdf.INFINITE_RECT())["blocks"]


def _glyphs(span: dict) -> Iterator[Glyph]:
    style = Style(span["font"], span["size"], span["color"], span["alpha"])
    for ch in span["chars"]:
        if not ch.get("synthetic"):
            yield Glyph(ch["c"], ch["origin"], ch["bbox"], style)


def _all_glyphs(page: pdf.Page) -> list[Glyph]:
    return [
        glyph
        for block in _blocks(page)
        for line in block.get("lines", [])
        for span in line["spans"]
        for glyph in _glyphs(span)
    ]


def _same_paragraph(first: Line, second: Line) -> bool:
    a, b = first.glyphs[0], second.glyphs[0]
    return (
        abs(a.style.size - b.style.size) <= 0.25
        and abs(a.start[0] - b.start[0]) <= a.style.size
        and 0.5 * a.style.size <= b.start[1] - a.start[1] <= 1.5 * first.bbox.height
        and first.reason == second.reason
    )


def iter_targets(page: pdf.Page) -> list[Target]:
    """按 block、相邻行基线和缩进划分可见段落；只读项同样返回。"""
    blocks = _blocks(page)
    visible = page.rect * page.derotation_matrix
    type3 = {f[3].split("+")[-1] for f in page.get_fonts(full=True) if f[2] == "Type3"}
    hidden = {
        (round(x, 2), round(y, 2))
        for trace in page.get_texttrace()
        if trace["type"] == 3
        for _, _, (x, y), _ in trace["chars"]
    }
    result: list[Target] = []
    page_glyphs: list[Glyph] = []
    for block_id, block in enumerate(blocks):
        groups: list[list[Line]] = []
        for line in block.get("lines", []):
            chars = [g for span in line["spans"] for g in _glyphs(span)]
            page_glyphs.extend(chars)
            bbox = pdf.Rect(line["bbox"])
            if not chars or not bbox.intersects(visible):
                continue
            reason = ""
            if line["wmode"] or abs(line["dir"][1]) > 0.001 or line["dir"][0] < 0.999:
                reason = "竖排或旋转文字"
            elif not (visible + (-0.5, -0.5, 0.5, 0.5)).contains(bbox):
                reason = "文字跨越裁剪边界"
            elif any(g.style.font.split("+")[-1] in type3 for g in chars):
                reason = "Type3 字体"
            elif any(
                g.style.alpha != 255 or (round(g.start[0], 2), round(g.start[1], 2)) in hidden
                for g in chars
            ):
                reason = "不可见或透明文字"
            elif any(c.char == "�" or unicodedata.category(c.char) == "Co" for c in chars):
                reason = "文字编码缺失"
            row = Line(chars, bbox, reason)
            if groups and _same_paragraph(groups[-1][-1], row):
                groups[-1].append(row)
            else:
                groups.append([row])
        for group_id, rows in enumerate(groups):
            text = "\n".join("".join(g.char for g in row.glyphs) for row in rows)
            if text.strip():
                result.append(
                    Target(
                        f"{block_id + 1}.{group_id + 1}",
                        text,
                        _union(r.bbox for r in rows),
                        rows,
                        page_glyphs,
                        rows[0].reason,
                    )
                )
    return result


def _replacement(text: str, mode: str) -> str:
    size = len(text.replace("\n", ""))
    if mode == "short":
        return "" if size <= 1 else ("改" if text != "改" else "新")
    if mode == "mixed":
        return "核对 PDF 2026"
    if mode == "long":
        sentence = "本次回写验证新增文字及自动换行。"
        count = size + max(4, size // 3)
        return (sentence * (count // len(sentence) + 1))[:count]
    if mode == "same":
        return text
    raise ValueError(f"未知模式 {mode}")


def _layout(page: pdf.Page, target: Target, mode: str, text: str, font_dir: Path) -> list[Placed]:
    faces: dict[tuple[str, str], Face] = {}

    def place(char: str, origin: tuple[float, float], style: Style) -> Placed:
        key = (style.font, char)
        if key not in faces:
            try:
                faces[key] = resolve_char(page, style.font, char, font_dir)
            except ValueError as exc:
                raise TrialFailure("缺少可用字形") from exc
        return Placed(char, origin, style, faces[key])

    if mode == "same":
        return [place(g.char, g.start, g.style) for line in target.rows for g in line.glyphs]
    first = target.rows[0].glyphs[0]
    style = first.style
    pitch = (
        (target.rows[-1].glyphs[0].start[1] - first.start[1]) / (len(target.rows) - 1)
        if len(target.rows) > 1
        else max(target.bbox.height, style.size * 1.2)
    )
    left, baseline = first.start
    x = left
    placed = []
    for char in text:
        item = place(char, (x, baseline), style)
        advance = item.face.font.text_length(item.face.char, fontsize=style.size)
        if x > left and x + advance > target.bbox.x1 + 0.1:
            x, baseline = left, baseline + pitch
            item.start = (x, baseline)
        placed.append(item)
        x += advance
    return placed


def _key(char: str, x: float, y: float) -> tuple[str, int, int]:
    return char, floor(x), floor(y)


class _Inventory:
    """按字与坐标匹配；重复字形必须逐个核销。"""

    def __init__(self, glyphs: list[Glyph]) -> None:
        self.cells: dict[tuple[str, int, int], list[Glyph]] = defaultdict(list)
        for glyph in glyphs:
            self.cells[_key(glyph.char, *glyph.start)].append(glyph)
        self.count = len(glyphs)

    def take(
        self, char: str, origin: tuple[float, float], original: Glyph | None = None
    ) -> Glyph | None:
        x, y = origin
        for col in range(floor(x - 0.5), floor(x + 0.5) + 1):
            for row in range(floor(y - 0.5), floor(y + 0.5) + 1):
                cell = self.cells.get((char, col, row), [])
                for i, g in enumerate(cell):
                    if max(abs(x - g.start[0]), abs(y - g.start[1])) > 0.5:
                        continue
                    if original and (
                        g.style != original.style
                        or max(abs(a - b) for a, b in zip(original.box, g.box, strict=True)) > 0.5
                    ):
                        continue
                    self.count -= 1
                    return cell.pop(i)
        return None


def _verify_neighbors(page: pdf.Page, neighbors: list[Glyph]) -> _Inventory:
    actual = _Inventory(_all_glyphs(page))
    for glyph in neighbors:
        if actual.take(glyph.char, glyph.start, glyph) is None:
            raise TrialFailure("邻字被删除或位置样式改变")
    return actual


def _private_font(page: pdf.Page, name: str, original_xref: int) -> int:
    """TextWriter 可重用旧字体；只给新绘制指令的资源名绑定私有映射。"""
    mu = pdf.mupdf
    native = mu.pdf_document_from_fz_document(page.parent.this)
    page_dict = mu.pdf_load_object(native, page.xref)
    resources = mu.pdf_copy_dict(mu.pdf_dict_gets_inheritable(page_dict, "Resources"))
    fonts = mu.pdf_copy_dict(mu.pdf_dict_gets(resources, "Font"))
    clone = mu.pdf_add_object(native, mu.pdf_copy_dict(mu.pdf_load_object(native, original_xref)))
    mu.pdf_dict_puts(fonts, name, clone)
    mu.pdf_dict_puts(resources, "Font", fonts)
    mu.pdf_dict_puts(page_dict, "Resources", resources)
    return mu.pdf_to_num(clone)


def _new_cmap(page: pdf.Page, xref: int, items: list[Placed]) -> None:
    """仅为新写入的专属字体建立本次字符的精确 ToUnicode 映射。"""
    mapping: dict[int, str] = {}
    for item in items:
        gid = item.face.font.has_glyph(ord(item.face.char))
        if gid in mapping and mapping[gid] != item.char:
            raise TrialFailure("同一字形需要不同的 Unicode 映射")
        mapping[gid] = item.char
    body = [
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
        "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
        "/CMapName /FRPDF-Spike-UCS def /CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    entries = [f"<{gid:04X}> <{char.encode('utf-16-be').hex()}>" for gid, char in mapping.items()]
    for index in range(0, len(entries), 100):
        chunk = entries[index : index + 100]
        body += [f"{len(chunk)} beginbfchar", *chunk, "endbfchar"]
    body.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    doc = page.parent
    cmap = new_stream(doc, "\n".join(body).encode("ascii"))
    doc.xref_set_key(xref, "ToUnicode", f"{cmap} 0 R")


def _write(page: pdf.Page, placed: list[Placed]) -> None:
    batches: dict[tuple[int, int], list[Placed]] = defaultdict(list)
    with _full_page(page) as matrix:
        cjk_ops: list[str] = []
        resources = {
            f[3].split("+")[-1]: f[4]
            for f in page.get_fonts(full=True)
            if f[-1] == 0
            and f[5] in ("UniGB-UCS2-H", "UniGB-UTF16-H")
            and re.fullmatch(r"[A-Za-z0-9_.-]+", f[4])
        }
        for item in placed:
            if item.face.resource:
                name = resources.get(item.style.font)
                if name is None:
                    raise TrialFailure("原页缺少可复用的中文字体资源")
                # 复用已有的 Unicode CMap，不在 journal 操作中二次安装 CJK 字体。
                origin = pdf.Point(item.start) * matrix * ~page.transformation_matrix
                r, g, b = pdf.sRGB_to_pdf(item.style.color)
                code = item.face.char.encode("utf-16-be").hex()
                cjk_ops.append(
                    f"{r:.6f} {g:.6f} {b:.6f} rg BT /{name} {item.style.size:.6f} Tf "
                    f"1 0 0 1 {origin.x:.6f} {origin.y:.6f} Tm <{code}> Tj ET"
                )
            else:
                batches[(item.style.color, id(item.face.font))].append(item)
        if cjk_ops:
            original = page.read_contents()
            stream = new_stream(
                page.parent,
                b"q\n" + original + b"\nQ\nq\n" + "\n".join(cjk_ops).encode("ascii") + b"\nQ\n",
            )
            page.set_contents(stream)
        for (color, _), items in batches.items():
            writer = pdf.TextWriter(page.rect)
            for item in items:
                writer.append(
                    pdf.Point(item.start) * matrix,
                    item.face.char,
                    font=item.face.font,
                    fontsize=item.style.size,
                )
            first_new_xref = page.parent.xref_length()
            old_names = {f[4] for f in page.get_fonts(full=True) if f[-1] == 0}
            writer.write_text(page, color=pdf.sRGB_to_pdf(color))
            new_fonts = [
                f
                for f in page.get_fonts(full=True)
                if f[-1] == 0 and f[4] not in old_names and f[5] == "Identity-H"
            ]
            if len(new_fonts) == 1:
                entry = new_fonts[0]
                xref = (
                    entry[0]
                    if entry[0] >= first_new_xref
                    else _private_font(page, entry[4], entry[0])
                )
                _new_cmap(page, xref, items)


def _render(page: pdf.Page) -> Image.Image:
    pix = page.get_pixmap(dpi=144, colorspace=pdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)


def _require_visible_glyphs(page: pdf.Page, background: Image.Image, written: list[Glyph]) -> None:
    """与仅删除旧字后的底图比较，逐个检查写入字符是否留下墨迹。"""
    diff = ImageChops.difference(background, _render(page))
    mask = diff.point(([0] * 9 + [255] * 247) * 3)
    to_pixels = page.rotation_matrix * pdf.Matrix(2, 2)
    image_box = pdf.IRect(0, 0, *mask.size)
    regions = [
        (pdf.Rect(g.box) * to_pixels).irect & image_box for g in written if not g.char.isspace()
    ]
    for index, rect in enumerate(regions):
        if rect.is_empty:
            raise TrialFailure("写入字形缺少可见墨迹")
        own = mask.crop(tuple(rect))
        for other_index, other in enumerate(regions):
            overlap = rect & other
            if index != other_index and not overlap.is_empty:
                # 两字共享的像素不足以证明这一个字被绘制。
                own.paste(0, tuple(overlap + (-rect.x0, -rect.y0, -rect.x0, -rect.y0)))
        if own.getbbox() is None:
            raise TrialFailure("写入字形缺少可见墨迹")


def apply_trial(
    doc: pdf.Document,
    page_no: int,
    target: Target,
    mode: str,
    font_dir: Path,
    *,
    source_index: SourceIndex | None = None,
) -> Outcome:
    """在原件的独立内存副本上执行一次试验。校验失败时撤销。"""
    if target.reason:
        raise TrialFailure(target.reason)
    if not doc.permissions & pdf.PDF_PERM_MODIFY:
        raise TrialFailure("文档限制修改")
    page = doc[page_no]
    if any(page.annots(types=[pdf.PDF_ANNOT_REDACT]) or []):
        raise TrialFailure("页面已有待执行的涂销")
    replacement = _replacement(target.text, mode)
    glyphs = [glyph for row in target.rows for glyph in row.glyphs]
    source = capture_source_glyphs(page, glyphs, source_index) if mode == "same" else None
    placed = [] if source is not None else _layout(page, target, mode, replacement, font_dir)
    expected = glyphs if source is not None else placed
    selected = {id(glyph) for glyph in glyphs}
    neighbors = [glyph for glyph in target.page_glyphs if id(glyph) not in selected]
    if not doc.journal_is_enabled():
        doc.journal_enable()
    initial_position = doc.journal_position()[0]
    doc.journal_start_op("段落回写试验")
    try:
        with _full_page(page) as matrix:
            for line in target.rows:
                box = line.bbox * matrix
                inset = box.height * 0.2
                box.y0 += inset
                box.y1 -= inset
                page.add_redact_annot(box, fill=False, cross_out=False)
            try:
                apply_text_redactions(page)
            except UnsupportedStroke as exc:
                raise TrialFailure(f"无法安全保留文字描边：{exc}") from exc
        if _verify_neighbors(page, neighbors).count:
            raise TrialFailure("原字形未完全删除")
        background = _render(page) if mode != "same" and placed else None
        if source is None:
            _write(page, placed)
        else:
            write_source_glyphs(page, source)
        rest = _verify_neighbors(page, neighbors)
        written = []
        for item in expected:
            g = rest.take(item.char, item.start)
            if g is None:
                raise TrialFailure("写入字符或基线不符")
            written.append(g)
        if rest.count:
            raise TrialFailure("出现额外字形")
        bbox = target.bbox | _union(pdf.Rect(g.box) for g in written)
        if mode != "same":
            visible = page.rect * page.derotation_matrix
            if not (visible + (-0.5, -0.5, 0.5, 0.5)).contains(bbox):
                raise TrialFailure("新文字溢出页面")
            # 按行检查新字占用区，容许字体边框在行间的微小交叠。
            row_boxes: dict[float, pdf.Rect] = defaultdict(pdf.Rect)
            for g in written:
                row_boxes[round(g.start[1], 2)] |= pdf.Rect(g.box)
            for rect in row_boxes.values():
                inset = rect.height * 0.2
                rect.y0 += inset
                rect.y1 -= inset
                if any(rect.intersects(pdf.Rect(g.box)) for g in neighbors if g.char.strip()):
                    raise TrialFailure("新文字覆盖相邻段落")
            if background is not None:
                _require_visible_glyphs(page, background, written)
    except Exception:
        doc.journal_stop_op()
        if doc.journal_position()[0] > initial_position:
            doc.journal_undo()
        raise
    doc.journal_stop_op()
    return Outcome(
        bbox,
        replacement,
        "原 PDF 字形资源"
        if source is not None
        else "、".join(sorted({p.face.source for p in placed})),
        len({round(p.start[1], 2) for p in expected}),
    )
