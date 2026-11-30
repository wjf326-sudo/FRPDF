"""阶段 0.6：QGraphicsTextItem 预览与 PyMuPDF 写入的换行对照。"""

from __future__ import annotations

import hashlib
import logging
import os
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
FONT_PATH = ROOT / "assets" / "fonts" / "NotoSansSC-Regular.otf"
SAMPLE = (
    "2026年，FRPDF 把中文句子、English words、数字 3.14 和标点放在同一段里。"
    "第二句继续检查自动换行：宽度变窄以后，英文单词和中文应当重新折行。"
)
FONT_SIZE = 16.0
LINE_HEIGHT = 24.0
ORIGIN = (72.0, 80.0)
WIDTHS = (220.0, 380.0)
ERROR_LIMIT = 1.0
POSITION_TOLERANCE = 0.05
FACE_FAMILY = "FRPDF Trial Noto Sans SC"
WRAP_RULE = "WrapAtWordBoundaryOrAnywhere"
_APP: Any = None


class LayoutMismatch(Exception):
    """Qt 与 PDF 的换行或行尾超出验收范围。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class QtLine:
    """Qt 一行的文本和排版位置，坐标在段落左上角、单位 pt。"""

    text: str
    start: int
    end: int
    start_x: float
    end_x: float
    baseline: float

    @property
    def width(self) -> float:
        return self.end_x - self.start_x


@dataclass(frozen=True)
class PdfLine:
    """重开 PDF 后从实际绘制取得的行首、行尾和基线，单位 pt。"""

    text: str
    end_x: float
    start_x: float
    baseline: float
    problem: str = ""


@dataclass(frozen=True)
class LineError:
    text: str
    qt_start: float
    qt_end: float
    pdf_end: float | None
    absolute: float | None
    relative: float | None
    baseline: float
    ok: bool
    reason: str
    pdf_start: float | None = None
    pdf_baseline: float | None = None


def editor_point_size(size_pt: float, logical_dpi: float) -> float:
    """把页面 pt 字号换成 Qt 的 point size，抵消逻辑 DPI 的像素换算。"""
    return size_pt * 72.0 / logical_dpi


def relative_error(qt_start: float, qt_end: float, pdf_end: float) -> float:
    """行尾相对误差，单位是百分数，比较前不舍入。"""
    width = qt_end - qt_start
    if width <= 0:
        raise LayoutMismatch("Qt 行的有效排版宽度不是正数")
    return abs(pdf_end - qt_end) / width * 100.0


def assess(qt_lines: list[QtLine], pdf_lines: list[PdfLine]) -> list[LineError]:
    """逐行对照换行和行尾。任一相对误差大于或等于 1% 即失败。"""
    rows: list[LineError] = []
    count = max(len(qt_lines), len(pdf_lines))
    for index in range(count):
        qt = qt_lines[index] if index < len(qt_lines) else None
        pdf = pdf_lines[index] if index < len(pdf_lines) else None
        if qt is None or pdf is None or not _same_text(qt.text, pdf.text):
            expected = qt.text if qt is not None else ""
            actual = pdf.text if pdf is not None else ""
            rows.append(
                LineError(
                    expected or actual,
                    qt.start_x if qt else 0.0,
                    qt.end_x if qt else 0.0,
                    pdf.end_x if pdf else None,
                    None,
                    None,
                    qt.baseline if qt else 0.0,
                    False,
                    f"第 {index + 1} 行换行不一致：Qt「{expected}」，PDF「{actual}」",
                    pdf.start_x if pdf else None,
                    pdf.baseline if pdf else None,
                )
            )
            continue
        ratio = relative_error(qt.start_x, qt.end_x, pdf.end_x)
        absolute = abs(pdf.end_x - qt.end_x)
        reason = pdf.problem
        if not reason and abs(pdf.baseline - qt.baseline) > POSITION_TOLERANCE:
            reason = f"基线偏移 {pdf.baseline - qt.baseline:.6f} pt"
        if not reason and abs(pdf.start_x - qt.start_x) > POSITION_TOLERANCE:
            reason = f"行首偏移 {pdf.start_x - qt.start_x:.6f} pt"
        if not reason and ratio >= ERROR_LIMIT:
            reason = f"行尾相对误差 {ratio:.6f}%"
        rows.append(
            LineError(
                qt.text,
                qt.start_x,
                qt.end_x,
                pdf.end_x,
                absolute,
                ratio,
                qt.baseline,
                not reason,
                f"第 {index + 1} 行{reason}" if reason else "",
                pdf.start_x,
                pdf.baseline,
            )
        )
    return rows


def prepare_face(source: Path = FONT_PATH) -> tuple[bytes, str]:
    """规范化 Noto，并改成唯一族名。返回同一份字体字节和 SHA-256。"""
    from scripts.noto_cff import normalize_noto

    normalized = normalize_noto(source.read_bytes())
    renamed = _rename_face(normalized, FACE_FAMILY)
    return renamed, hashlib.sha256(renamed).hexdigest()


def layout_item(text: str, width: float, face: bytes) -> tuple[Any, list[QtLine], dict[str, Any]]:
    """用真实的 QGraphicsTextItem 排版，返回条目、行和字体核对信息。"""
    app = _ensure_app()
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import (
        QFont,
        QFontDatabase,
        QFontInfo,
        QTextBlockFormat,
        QTextCursor,
        QTextOption,
    )
    from PySide6.QtWidgets import QGraphicsTextItem

    screen = app.primaryScreen()
    logical_dpi = 96.0 if screen is None else float(screen.logicalDotsPerInchY())
    font_id = QFontDatabase.addApplicationFontFromData(QByteArray(face))
    if font_id < 0:
        raise LayoutMismatch("Qt 未能加载试验字体")
    families = list(QFontDatabase.applicationFontFamilies(font_id))
    if FACE_FAMILY not in families:
        raise LayoutMismatch(f"Qt 没有选用试验字面，实际族名为 {families}")
    font = QFont(FACE_FAMILY)
    font.setPointSizeF(editor_point_size(FONT_SIZE, logical_dpi))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setKerning(False)
    font.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
    if hasattr(QFont, "Tag"):
        font.setFeature(QFont.Tag("liga"), 0)
    item = QGraphicsTextItem()
    item.setFont(font)
    item.setTextWidth(width)
    document = item.document()
    document.setDocumentMargin(0)
    document.setUseDesignMetrics(True)
    option = document.defaultTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    option.setAlignment(Qt.AlignmentFlag.AlignLeft)
    document.setDefaultTextOption(option)
    document.setDefaultFont(font)
    document.setPlainText(text)
    cursor = QTextCursor(document)
    cursor.select(QTextCursor.SelectionType.Document)
    block_format = QTextBlockFormat()
    fixed_height = QTextBlockFormat.LineHeightTypes.FixedHeight.value
    block_format.setLineHeight(LINE_HEIGHT, fixed_height)
    cursor.mergeBlockFormat(block_format)
    lines, glyph_families = _qt_lines(item)
    info = QFontInfo(item.font())
    chosen = {
        "family": info.family(),
        "glyph_families": sorted(glyph_families),
        "platform": app.platformName(),
        "style": info.styleName(),
        "point_size": float(info.pointSizeF()),
        "pixel_size": int(info.pixelSize()),
        "exact_match": bool(info.exactMatch()),
        "logical_dpi": logical_dpi,
        "editor_point_size": editor_point_size(FONT_SIZE, logical_dpi),
        "item_type": type(item).__name__,
        "wrap": WRAP_RULE,
        "line_height": LINE_HEIGHT,
        "font_size_pt": FONT_SIZE,
        "liga_disabled": hasattr(QFont, "Tag"),
    }
    if info.family() != FACE_FAMILY or glyph_families != {FACE_FAMILY}:
        raise LayoutMismatch(f"Qt 实际使用了下列字面：{sorted(glyph_families)}")
    if document.toPlainText() != text:
        raise LayoutMismatch("Qt 文档文本与输入不一致")
    return item, lines, chosen


def write_pdf(lines: list[QtLine], face: bytes, path: Path) -> None:
    """按 Qt 的折行把每行写到单页 PDF，再按非增量方式保存并留给调用方重开。"""
    document = pymupdf.open()
    page = document.new_page(width=612, height=792)
    font = pymupdf.Font(fontbuffer=face)
    writer = pymupdf.TextWriter(page.rect)
    for line in lines:
        # TextWriter 使用 PyMuPDF 页面坐标，本试验的未旋转合成页已是左上角原点。
        position = (ORIGIN[0] + line.start_x, ORIGIN[1] + line.baseline)
        writer.append(position, line.text, font=font, fontsize=FONT_SIZE)
    writer.write_text(page, color=(0, 0, 0))
    raw = document.tobytes()
    document.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    with pymupdf.open(stream=raw, filetype="pdf") as export:
        export.subset_fonts(fallback=True)
        export.save(temporary, garbage=3, deflate=True, use_objstms=1, incremental=False)
    os.replace(temporary, path)


def read_pdf_lines(path: Path, face: bytes) -> list[PdfLine]:
    """读取实际绘制的字形，使用渲染器给出的字形推进框右边界。"""
    with TTFont(BytesIO(face)) as font:
        expected_name = font["name"].getDebugName(6)
    grouped: dict[float, list[tuple[str, float, float, str]]] = {}
    with pymupdf.open(path) as document:
        page = document[0]
        pixmap = page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False, annots=False)
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples_mv)
        for span in page.get_texttrace():
            if span["wmode"] or span["dir"] != (1.0, 0.0):
                raise LayoutMismatch("PDF 含非横向文字，无法核对本试验的行坐标")
            actual_name = span["font"].split("+")[-1]
            for code, gid, (x, y), box in span["chars"]:
                char = chr(code) if 0 <= code <= 0x10FFFF else "\ufffd"
                problem = ""
                if actual_name != expected_name:
                    problem = f"PDF 使用了非试验字面 {actual_name}"
                elif not char.isspace() and (
                    gid <= 0
                    or span["type"] not in (0, 1)
                    or span["opacity"] <= 0
                    or not _has_ink(image, box)
                ):
                    problem = f"PDF 字形「{char}」缺少可见墨迹"
                grouped.setdefault(y, []).append((char, x, box[2], problem))
    result = []
    for baseline, chars in sorted(grouped.items()):
        chars.sort(key=lambda item: item[1])
        raw = "".join(item[0] for item in chars)
        trimmed = raw.rstrip(" \t\xa0")
        if not trimmed:
            continue
        kept = chars[: len(trimmed)]
        problem = next((item[3] for item in kept if item[3]), "")
        result.append(
            PdfLine(
                trimmed,
                kept[-1][2] - ORIGIN[0],
                kept[0][1] - ORIGIN[0],
                baseline - ORIGIN[1],
                problem,
            )
        )
    return result


def _has_ink(image: Image.Image, box: tuple[float, ...]) -> bool:
    region = (pymupdf.Rect(box) * pymupdf.Matrix(2, 2)).irect
    region &= pymupdf.IRect(0, 0, image.width, image.height)
    if region.is_empty:
        return False
    return any(channel[0] < 247 for channel in image.crop(tuple(region)).getextrema())


def run_width(width: float, directory: Path, face: bytes | None = None) -> dict[str, Any]:
    """排版、写入、重开并测量一个段落宽度。"""
    font_bytes, digest = (
        prepare_face() if face is None else (face, hashlib.sha256(face).hexdigest())
    )
    _require_coverage(font_bytes, SAMPLE)
    item, qt_lines, chosen = layout_item(SAMPLE, width, font_bytes)
    pdf_path = directory / f"layout-{width:.0f}.pdf"
    write_pdf(qt_lines, font_bytes, pdf_path)
    pdf_lines = read_pdf_lines(pdf_path, font_bytes)
    measured = assess(qt_lines, pdf_lines)
    qt_image, pdf_image = _save_images(item, qt_lines, pdf_path, measured, directory, width)
    failed = next((row for row in measured if not row.ok), None)
    return {
        "width": width,
        "status": "pass" if failed is None else "fail",
        "reason": "" if failed is None else failed.reason,
        "line_count": len(qt_lines),
        "breaks": [line.text for line in qt_lines],
        "font_sha256": digest,
        "qt": chosen,
        "max_relative_error": max((row.relative or 0.0) for row in measured) if measured else None,
        "max_line": _max_line(measured),
        "lines": [_line_dict(index, row) for index, row in enumerate(measured, start=1)],
        "images": [qt_image, pdf_image],
        "pdf": pdf_path.name,
    }


def run_all(out_dir: Path) -> dict[str, Any]:
    """跑两个宽度并写出 HTML 和 results.json。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    face, _digest = prepare_face()
    cases = [run_width(width, out_dir, face) for width in WIDTHS]
    summary = _summary(cases)
    payload = {"summary": summary, "cases": cases}
    from spikes.editor_report import write_report

    write_report(out_dir, summary, cases)
    import json

    (out_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload


def _qt_lines(item: Any) -> tuple[list[QtLine], set[str]]:
    document = item.document()
    document.documentLayout().documentSize()
    lines: list[QtLine] = []
    families: set[str] = set()
    block = document.firstBlock()
    while block.isValid():
        layout = block.layout()
        offset = layout.position()
        block_text = block.text().encode("utf-16-le")
        next_start = 0
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            start = line.textStart()
            stop = start + line.textLength()
            if start != next_start or 2 * stop > len(block_text):
                raise LayoutMismatch("Qt 行字符范围不连续")
            next_start = stop
            raw = block_text[2 * start : 2 * stop].decode("utf-16-le")
            trimmed = raw.rstrip(" \t")
            if not trimmed:
                continue
            for run in line.glyphRuns():
                raw_font = run.rawFont()
                if not raw_font.isValid() or 0 in run.glyphIndexes():
                    raise LayoutMismatch("Qt 排版存在不可用的字形")
                families.add(raw_font.familyName())
            end = start + len(trimmed.encode("utf-16-le")) // 2
            start_x = offset.x() + _cursor_x(line, start)
            end_x = offset.x() + _cursor_x(line, end)
            lines.append(
                QtLine(
                    trimmed,
                    block.position() + start,
                    block.position() + end,
                    start_x,
                    end_x,
                    offset.y() + line.y() + line.ascent(),
                )
            )
        if 2 * next_start != len(block_text):
            raise LayoutMismatch("Qt 行未覆盖整段文字")
        block = block.next()
    return lines, families


def _cursor_x(line: Any, position: int) -> float:
    value = line.cursorToX(position)
    if isinstance(value, tuple):
        return float(value[0])
    return float(value)


def _save_images(
    item: Any,
    lines: list[QtLine],
    pdf_path: Path,
    measured: list[LineError],
    directory: Path,
    width: float,
) -> tuple[str, str]:
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    from PySide6.QtWidgets import QGraphicsScene

    scene = QGraphicsScene()
    scene.addItem(item)
    bounds = item.boundingRect().adjusted(-8, -8, 28, 12)
    scale = 2.0
    image = QImage(
        int(bounds.width() * scale), int(bounds.height() * scale), QImage.Format.Format_RGB32
    )
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    scene.render(painter, QRectF(image.rect()), bounds)
    pen = QPen(QColor("#cf154b"))
    pen.setWidth(1)
    painter.setPen(pen)
    for line, row in zip(lines, measured, strict=False):
        y = (-bounds.top() + line.baseline) * scale
        start = (-bounds.left() + line.start_x) * scale
        end = (-bounds.left() + line.end_x) * scale
        painter.drawLine(int(start), int(y), int(end), int(y))
        painter.drawLine(int(start), int(y) - 4, int(start), int(y) + 4)
        painter.drawLine(int(end), int(y) - 6, int(end), int(y) + 6)
        if row.pdf_end is not None and row.pdf_baseline is not None:
            pdf_x = (-bounds.left() + row.pdf_end) * scale
            pdf_y = (-bounds.top() + row.pdf_baseline) * scale
            painter.setPen(QPen(QColor("#125b80")))
            painter.drawLine(int(pdf_x), int(pdf_y) - 8, int(pdf_x), int(pdf_y) + 8)
            painter.setPen(pen)
    painter.end()
    qt_path = directory / f"qt-{width:.0f}.png"
    image.save(str(qt_path))
    pdf_png = directory / f"pdf-{width:.0f}.png"
    _render_pdf(pdf_path, pdf_png, measured)
    return qt_path.name, pdf_png.name


def _render_pdf(pdf_path: Path, png_path: Path, measured: list[LineError]) -> None:
    with pymupdf.open(pdf_path) as document:
        pixmap = document[0].get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False)
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), bytes(pixmap.samples))
    draw = ImageDraw.Draw(image)
    scale = 144.0 / 72.0
    for row in measured:
        y = (ORIGIN[1] + row.baseline) * scale
        start = (ORIGIN[0] + row.qt_start) * scale
        qt_end = (ORIGIN[0] + row.qt_end) * scale
        draw.line((start, y, qt_end, y), fill=(207, 21, 75), width=2)
        if row.pdf_start is None or row.pdf_end is None or row.pdf_baseline is None:
            continue
        pdf_y = (ORIGIN[1] + row.pdf_baseline) * scale
        pdf_start = (ORIGIN[0] + row.pdf_start) * scale
        pdf_end = (ORIGIN[0] + row.pdf_end) * scale
        draw.line((pdf_start, pdf_y - 6, pdf_start, pdf_y + 6), fill=(18, 91, 128), width=2)
        draw.line((pdf_end, pdf_y - 8, pdf_end, pdf_y + 8), fill=(18, 91, 128), width=2)
    image.save(png_path)


def _same_text(expected: str, actual: str) -> bool:
    # CFF 子集的 ToUnicode 会输出兼容汉字和 U+00A0 空格。全角标点等按原码点比较。
    return _cjk_text(expected) == _cjk_text(actual).replace("\xa0", " ")


def _cjk_text(text: str) -> str:
    return "".join(
        unicodedata.normalize("NFC", char)
        if 0xF900 <= ord(char) <= 0xFAFF or 0x2F800 <= ord(char) <= 0x2FA1F
        else char
        for char in text
    )


def _require_coverage(face: bytes, text: str) -> None:
    with TTFont(BytesIO(face)) as font:
        cmap = font.getBestCmap() or {}
    missing = [char for char in set(text) if ord(char) not in cmap]
    if missing:
        raise LayoutMismatch("字体缺少字符：" + "".join(missing))


def _rename_face(data: bytes, family: str) -> bytes:
    with TTFont(BytesIO(data), recalcBBoxes=False, recalcTimestamp=False) as font:
        names = font["name"]
        ps_name = family.replace(" ", "")
        for name_id, value in ((1, family), (4, family), (6, ps_name), (16, family)):
            names.setName(value, name_id, 3, 1, 0x409)
            names.setName(value, name_id, 1, 0, 0)
        output = BytesIO()
        font.save(output)
        return output.getvalue()


def _line_dict(number: int, row: LineError) -> dict[str, Any]:
    return {
        "line": number,
        "text": row.text,
        "qt_start": row.qt_start,
        "qt_end": row.qt_end,
        "qt_baseline": row.baseline,
        "pdf_start": row.pdf_start,
        "pdf_end": row.pdf_end,
        "pdf_baseline": row.pdf_baseline,
        "absolute_pt": row.absolute,
        "relative_percent": row.relative,
        "ok": row.ok,
        "reason": row.reason,
    }


def _max_line(rows: list[LineError]) -> int | None:
    scored = (
        (row.relative, number) for number, row in enumerate(rows, 1) if row.relative is not None
    )
    winner = max(scored, key=lambda item: item[0], default=None)
    return winner[1] if winner else None


def _ensure_app() -> Any:
    global _APP
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    current = QApplication.instance()
    if current is not None:
        if not isinstance(current, QApplication) or current.platformName() != "offscreen":
            raise LayoutMismatch("此试验需要 offscreen QApplication")
        return current
    _APP = QApplication([])
    return _APP


def _summary(cases: list[dict[str, Any]]) -> dict[str, Any]:
    import platform
    import sys

    import pymupdf
    from PySide6 import __version__ as pyside_version
    from PySide6.QtCore import qVersion

    passed = all(case["status"] == "pass" for case in cases)
    widths_differ = len({tuple(case["breaks"]) for case in cases}) == len(cases)
    version = pymupdf.version
    mupdf = version[1] if isinstance(version, tuple) else ""
    pymupdf_version = version[0] if isinstance(version, tuple) else str(version)
    maximum = max((case["max_relative_error"] or 0.0) for case in cases)
    max_case = max(cases, key=lambda case: case["max_relative_error"] or 0.0)
    if passed and widths_differ:
        conclusion = (
            f"两个宽度都通过。最大行尾相对误差 {maximum:.6f}%，"
            f"在宽度 {max_case['width']:.0f} pt 的第 {max_case['max_line']} 行。"
        )
    else:
        conclusion = "编辑器预览和 PDF 行尾没有同时达到严格小于 1% 的要求。"
    return {
        "accepted": passed and widths_differ,
        "conclusion": conclusion,
        "max_relative_error": maximum,
        "max_width": max_case["width"],
        "max_line": max_case["max_line"],
        "python": sys.version.split()[0],
        "qt": qVersion(),
        "pyside": pyside_version,
        "pymupdf": pymupdf_version,
        "mupdf": mupdf,
        "logical_dpi": cases[0]["qt"]["logical_dpi"],
        "platform": platform.platform(),
        "notes": [
            "换行规则是 WrapAtWordBoundaryOrAnywhere，左对齐，没有手动换行。",
            f"字号 {FONT_SIZE:g} pt，固定行高 {LINE_HEIGHT:g} pt。",
            "Qt 字号设为页面字号乘以 72 / 逻辑 DPI。",
            "行尾比较的是末个非空白字符之后的排版位置。",
            "PDF 使用实际渲染字形的推进框，以物理行序核对换行、行首和基线。",
            "行首与基线坐标容差为 0.05 pt。红线标注 Qt 排版，蓝色标记标注 PDF 实测位置。",
            "相对误差是绝对误差除以 Qt 该行有效排版宽度，再乘 100。每一行都必须严格小于 1%。",
        ],
    }
