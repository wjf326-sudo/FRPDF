"""Edit page text in Qt and export the positions from that same layout."""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby
from math import isfinite
from unicodedata import east_asian_width

import pymupdf
from PySide6.QtCore import QByteArray, QEvent, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QInputMethodEvent,
    QKeyEvent,
    QTextBlock,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsTextItem

from frpdf.core.document import PdfDocument
from frpdf.core.fonts import FontFace, FontRequest, FontResolutionError, FontResolver
from frpdf.core.geometry import Rect
from frpdf.core.text_edit import TextEditError
from frpdf.core.text_layout import PositionedRun, RunStyle
from frpdf.core.text_model import Align, TextBlock, TextSpan

_UNITS = 32
_MIN_FIT_SIZE = 6.0
_FRAME_TOLERANCE = 0.5
_STYLE_PROPERTY = QTextFormat.Property.UserProperty.value + 1
_REGISTERED: set[str] = set()
_GLYPH_FIELDS = (
    QTextLayout.GlyphRunRetrievalFlag.RetrieveGlyphIndexes
    | QTextLayout.GlyphRunRetrievalFlag.RetrieveGlyphPositions
    | QTextLayout.GlyphRunRetrievalFlag.RetrieveStringIndexes
)
_ALIGNMENTS = {
    Align.LEFT: Qt.AlignmentFlag.AlignLeft,
    Align.CENTER: Qt.AlignmentFlag.AlignHCenter,
    Align.RIGHT: Qt.AlignmentFlag.AlignRight,
    Align.JUSTIFY: Qt.AlignmentFlag.AlignJustify,
}


@dataclass(frozen=True, slots=True)
class _Style:
    request: FontRequest
    actual: RunStyle
    original: FontRequest | None = None
    family: str = ""


@dataclass(frozen=True, slots=True)
class FormatState:
    """The active character and paragraph settings displayed by the toolbar."""

    family: str
    face_name: str
    size: float
    color: int
    bold: bool
    italic: bool
    underline: bool
    strike: bool
    align: Align
    line_pitch: float


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _request(span: TextSpan) -> FontRequest:
    return FontRequest(
        span.font_name,
        bool(span.flags & pymupdf.TEXT_FONT_BOLD),
        bool(span.flags & pymupdf.TEXT_FONT_ITALIC),
        span.font_xref or None,
    )


class TextBlockEditor(QGraphicsTextItem):
    """Edit one text block in its page item's display coordinates."""

    commit_requested = Signal()
    cancel_requested = Signal()
    changed = Signal()
    format_changed = Signal()

    def __init__(
        self,
        block: TextBlock | None,
        rect: Rect,
        resolver: FontResolver,
        document: PdfDocument,
        page_no: int,
        parent: QGraphicsItem | None,
    ) -> None:
        super().__init__(parent)
        self._resolver = resolver
        self._system_resolver: FontResolver | None = None
        self._pdf = document
        self._page_no = page_no
        self._rect = rect
        self._original_baseline = block.lines[0].baseline if block and block.lines else None
        self._original_last_baseline = block.lines[-1].baseline if block and block.lines else None
        self._styles: list[_Style] = []
        self._fonts: dict[str, pymupdf.Font] = {}
        self._composing = False
        self._formatting = False

        self.setObjectName("textBlockEditor")
        self.setZValue(4)
        self.setScale(1 / _UNITS)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemAcceptsInputMethod)
        self.set_text_width(rect[2] - rect[0])

        text = self.document()
        text.setDocumentMargin(0)
        text.setUseDesignMetrics(True)
        text.setUndoRedoEnabled(False)
        option = text.defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        option.setTextDirection(Qt.LayoutDirection.LeftToRight)
        text.setDefaultTextOption(option)
        paragraph = QTextBlockFormat()
        if block is not None:
            paragraph.setAlignment(_ALIGNMENTS[block.align])
            paragraph.setLineHeight(
                block.line_pitch * _UNITS, QTextBlockFormat.LineHeightTypes.FixedHeight.value
            )
        self._initialize(block, paragraph)
        text.setUndoRedoEnabled(True)
        text.setModified(False)
        self._anchor()

        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self._apply_pending_style)
        text.contentsChanged.connect(self._on_changed)

    @property
    def composing(self) -> bool:
        """Whether the IME has provisional text in the layout."""
        return self._composing

    def stop(self) -> None:
        """Stop pending draft work before the controller detaches this editor."""
        self._refresh.stop()

    def text(self) -> str:
        """Return committed text without transforming nonbreaking spaces."""
        paragraphs = []
        block = self.document().firstBlock()
        while block.isValid():
            paragraphs.append(block.text())
            block = block.next()
        return "\n".join(paragraphs)

    def set_text_width(self, width: float) -> None:
        """Set the paragraph wrap width in displayed page points."""
        if not isfinite(width) or width <= 0:
            raise TextEditError(self.tr("文字框宽度必须大于零。"))
        x0, y0, _, y1 = self._rect
        self._rect = (x0, y0, x0 + width, y1)
        self.setTextWidth(width * _UNITS)

    def fits_frame(self) -> bool:
        """Check the draft's drawn extent without changing text or formatting."""
        return self._composing or not self.text().strip() or self._layout_fits(self.document())

    def _layout_fits(self, document: QTextDocument) -> bool:
        document.documentLayout().documentSize()
        x0, _, x1, y1 = self._rect
        height_origin = self._layout_top(document)
        right_limit = (x1 - x0 + _FRAME_TOLERANCE) * _UNITS
        bottom_limit = (y1 - height_origin + _FRAME_TOLERANCE) * _UNITS
        last_baseline = self._original_last_baseline
        block = document.firstBlock()
        while block.isValid():
            layout = block.layout()
            offset = layout.position()
            for index in range(layout.lineCount()):
                line = layout.lineAt(index)
                if line.naturalTextRect().right() + offset.x() > right_limit:
                    return False
                if last_baseline is not None:
                    baseline = (offset.y() + line.y() + line.ascent()) / _UNITS + height_origin
                    if baseline > last_baseline + _FRAME_TOLERANCE:
                        return False
                for run in line.glyphRuns():
                    font = run.rawFont()
                    underline = (
                        font.underlinePosition() + font.lineThickness() if run.underline() else None
                    )
                    for glyph, position in zip(run.glyphIndexes(), run.positions(), strict=True):
                        ink = font.boundingRect(glyph).translated(position + offset)
                        bottom = ink.bottom()
                        if underline is not None:
                            bottom = max(bottom, position.y() + offset.y() + underline)
                        if (
                            ink.right() > right_limit
                            or last_baseline is None
                            and bottom > bottom_limit
                        ):
                            return False
            block = block.next()
        return True

    def shrink_to_frame(self) -> bool:
        """Explicitly reduce the draft's font sizes and line spacing to fit."""
        if self._composing:
            return False
        if self.fits_frame():
            return True

        text_formats: list[tuple[int, int, QTextCharFormat, _Style]] = []
        fixed_pitches: list[tuple[int, QTextBlockFormat]] = []
        source = self.document()
        block = source.firstBlock()
        while block.isValid():
            for fragment in block:
                part = fragment.fragment()
                if part.isValid():
                    fmt = part.charFormat()
                    start = part.position()
                    text_formats.append((start, start + part.length(), fmt, self._style_of(fmt)))
            if not block.text():
                fmt = block.charFormat()
                text_formats.append((block.position(), block.position(), fmt, self._style_of(fmt)))
            paragraph = block.blockFormat()
            if paragraph.lineHeightType() == QTextBlockFormat.LineHeightTypes.FixedHeight.value:
                fixed_pitches.append((block.position(), paragraph))
            block = block.next()

        minimum = max(
            (_MIN_FIT_SIZE / style.actual.size for _, _, _, style in text_formats), default=1.0
        )
        if minimum >= 1.0:
            return False
        trial = source.clone()
        trial.setUndoRedoEnabled(False)

        def formats(
            ratio: float, *, measure: bool
        ) -> tuple[list[tuple[int, int, QTextCharFormat]], list[tuple[int, QTextBlockFormat]]]:
            characters = []
            for start, stop, fmt, style in text_formats:
                size = style.actual.size * ratio
                if measure:
                    new = QTextCharFormat(fmt)
                    font = new.font()
                    font.setPixelSize(max(1, round(size * _UNITS)))
                    new.setFont(font)
                else:
                    new = self._format(replace(style, actual=replace(style.actual, size=size)))
                characters.append((start, stop, new))
            paragraphs = []
            for position, fmt in fixed_pitches:
                new_block = QTextBlockFormat(fmt)
                new_block.setLineHeight(fmt.lineHeight() * ratio, fmt.lineHeightType())
                paragraphs.append((position, new_block))
            return characters, paragraphs

        self._write_formats(trial, *formats(minimum, measure=True))
        if not self._layout_fits(trial):
            return False
        lower, upper = minimum, 1.0
        for _ in range(12):
            ratio = (lower + upper) / 2
            self._write_formats(trial, *formats(ratio, measure=True))
            if self._layout_fits(trial):
                lower = ratio
            else:
                upper = ratio
        characters, paragraphs = formats(lower, measure=False)
        self._apply_updates(characters, paragraphs, self.textCursor())
        return True

    def reflow_source_lines(self) -> None:
        """Join the source's display lines so Qt can wrap the resized paragraph."""
        if self._composing:
            raise TextEditError(self.tr("请先完成输入法选字。"))
        joins = []
        block = self.document().firstBlock()
        following = block.next()
        while following.isValid():
            left, right = block.text(), following.text()
            if left and right:
                before, after = left[-1], right[0]
                east_asian = all(
                    east_asian_width(char) in ("W", "F", "H") for char in (before, after)
                )
                separator = " " if not (before.isspace() or after.isspace() or east_asian) else ""
                joins.append((following.position() - 1, separator))
            block, following = following, following.next()
        if not joins:
            return

        cursor = QTextCursor(self.document())
        self._formatting = True
        cursor.beginEditBlock()
        try:
            for offset, separator in reversed(joins):
                cursor.setPosition(offset)
                preceding = cursor.charFormat()
                cursor.deleteChar()
                if separator:
                    cursor.insertText(separator, preceding)
        finally:
            cursor.endEditBlock()
            self._formatting = False
        self._anchor()
        self.changed.emit()
        self.format_changed.emit()

    def begin_at(self, page_point: QPointF) -> None:
        """Place the caret at the nearest insertion point to the page click."""
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = self.mapFromParent(page_point)
        position = self.document().documentLayout().hitTest(point, Qt.HitTestAccuracy.FuzzyHit)
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(position, self.document().characterCount() - 1)))
        self.setTextCursor(cursor)

    def setTextCursor(self, cursor: QTextCursor) -> None:
        super().setTextCursor(cursor)
        self.format_changed.emit()

    def sceneEvent(self, event: QEvent) -> bool:
        watch = event.type() in (
            QEvent.Type.GraphicsSceneMousePress,
            QEvent.Type.GraphicsSceneMouseMove,
            QEvent.Type.GraphicsSceneMouseRelease,
            QEvent.Type.GraphicsSceneMouseDoubleClick,
            QEvent.Type.KeyPress,
        )
        before = self.textCursor() if watch else None
        handled = super().sceneEvent(event)
        if before is not None and before != self.textCursor():
            self.format_changed.emit()
        return handled

    def _style_of(self, fmt: QTextCharFormat) -> _Style:
        key = fmt.property(_STYLE_PROPERTY)
        return (
            self._styles[key]
            if isinstance(key, int) and 0 <= key < len(self._styles)
            else self._styles[0]
        )

    def format_state(self) -> FormatState:
        """Read the caret style, or the first selected character's style."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.setPosition(cursor.selectionStart())
            paragraph = cursor.block()
            if cursor.position() < paragraph.position() + paragraph.length() - 1:
                cursor.movePosition(QTextCursor.MoveOperation.NextCharacter)
        char = self._style_of(cursor.charFormat())
        paragraph = cursor.block()
        fmt = paragraph.blockFormat()
        align = next(
            (value for value, bit in _ALIGNMENTS.items() if fmt.alignment() & bit), Align.LEFT
        )
        pitch = fmt.lineHeight() / _UNITS
        if fmt.lineHeightType() != QTextBlockFormat.LineHeightTypes.FixedHeight.value:
            layout = paragraph.layout()
            pitch = (
                layout.lineAt(0).height() / _UNITS
                if layout.lineCount()
                else char.actual.size * 1.25
            )
        return FormatState(
            char.family,
            char.actual.font.name,
            char.actual.size,
            char.actual.color,
            char.actual.bold,
            char.actual.italic,
            char.actual.underline,
            char.actual.strike,
            align,
            pitch,
        )

    def _restyle(
        self,
        content: str,
        previous: _Style,
        family: str | None,
        changes: dict[str, float | int | bool],
    ) -> list[tuple[str, QTextCharFormat]]:
        style = replace(previous.actual, **changes)
        selected = previous.family if family is None else family
        original = previous.original or previous.request
        request = (
            FontRequest(selected, style.bold, style.italic)
            if selected
            else replace(original, bold=style.bold, italic=style.italic)
        )
        if request == previous.request and selected == previous.family:
            if style == previous.actual:
                return []
            return [(content, self._format(replace(previous, actual=style)))]

        return [
            (
                value if content else "",
                self._format(_Style(request, replace(style, font=face), original, selected)),
            )
            for value, face in self._styled_faces(content or " ", request, selected)
        ]

    def apply_format(
        self,
        *,
        family: str | None = None,
        size: float | None = None,
        color: int | None = None,
        bold: bool | None = None,
        italic: bool | None = None,
        underline: bool | None = None,
        strike: bool | None = None,
        align: Align | None = None,
        line_pitch: float | None = None,
    ) -> None:
        """Apply one undoable format update to the selection or to the draft."""
        if self._composing:
            raise TextEditError(self.tr("请先完成输入法选字。"))
        if size is not None and (not isfinite(size) or not 0 < size * _UNITS < 2**31):
            raise TextEditError(self.tr("请输入有效的正数字号。"))
        if color is not None and (type(color) is not int or not 0 <= color <= 0xFFFFFF):
            raise TextEditError(self.tr("请输入有效的 RGB 颜色。"))
        if line_pitch is not None and (
            not isfinite(line_pitch) or not 0 < line_pitch * _UNITS < 2**31
        ):
            raise TextEditError(self.tr("请输入有效的正数行距。"))
        if align is not None and align not in _ALIGNMENTS:
            raise TextEditError(self.tr("无法识别所选的对齐方式。"))
        family = family.strip() if family is not None else None
        changes = {
            name: value
            for name, value in (
                ("size", size),
                ("color", color),
                ("bold", bold),
                ("italic", italic),
                ("underline", underline),
                ("strike", strike),
            )
            if value is not None
        }
        document = self.document()
        active = self.textCursor()
        selected = active.hasSelection()
        start = active.selectionStart() if selected else 0
        stop = active.selectionEnd() if selected else document.characterCount() - 1
        char_updates: list[tuple[int, int, QTextCharFormat]] = []
        block_updates: list[tuple[int, QTextBlockFormat]] = []
        block = document.findBlock(start)
        while block.isValid() and (not selected or block.position() < stop):
            if family is not None or changes:
                char_updates.extend(
                    self._character_changes(block, start, stop, active, family, changes)
                )
            paragraph = block.blockFormat()
            original = QTextBlockFormat(paragraph)
            if align is not None:
                paragraph.setAlignment(_ALIGNMENTS[align])
            if line_pitch is not None:
                paragraph.setLineHeight(
                    line_pitch * _UNITS, QTextBlockFormat.LineHeightTypes.FixedHeight.value
                )
            if paragraph != original:
                block_updates.append((block.position(), paragraph))
            block = block.next()
        if not char_updates and not block_updates:
            return

        self._apply_updates(char_updates, block_updates, active)

    def _apply_updates(
        self,
        char_updates: list[tuple[int, int, QTextCharFormat]],
        block_updates: list[tuple[int, QTextBlockFormat]],
        active: QTextCursor,
    ) -> None:
        document = self.document()
        self._formatting = True
        try:
            self._write_formats(document, char_updates, block_updates)
        finally:
            self._formatting = False
        # Rebuild the cursor with the original range to refresh its typing style.
        restored = QTextCursor(document)
        restored.setPosition(active.anchor())
        restored.setPosition(active.position(), QTextCursor.MoveMode.KeepAnchor)
        self._anchor()
        self.setTextCursor(restored)
        self.changed.emit()

    @staticmethod
    def _write_formats(
        document: QTextDocument,
        char_updates: list[tuple[int, int, QTextCharFormat]],
        block_updates: list[tuple[int, QTextBlockFormat]],
    ) -> None:
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        try:
            for start, stop, fmt in char_updates:
                cursor.setPosition(start)
                if start == stop:
                    cursor.setBlockCharFormat(fmt)
                else:
                    cursor.setPosition(stop, QTextCursor.MoveMode.KeepAnchor)
                    cursor.setCharFormat(fmt)
            for position, fmt in block_updates:
                cursor.setPosition(position)
                cursor.setBlockFormat(fmt)
        finally:
            cursor.endEditBlock()

    def _character_changes(
        self,
        block: QTextBlock,
        start: int,
        stop: int,
        active: QTextCursor,
        family: str | None,
        changes: dict[str, float | int | bool],
    ) -> list[tuple[int, int, QTextCharFormat]]:
        updates = []
        if not block.text():
            fmt = active.charFormat() if active.block() == block else block.charFormat()
            for _, new in self._restyle("", self._style_of(fmt), family, changes):
                updates.append((block.position(), block.position(), new))
            return updates
        for fragment in block:
            part = fragment.fragment()
            if not part.isValid():
                continue
            offset = part.position()
            left, right = max(start, offset), min(stop, offset + part.length())
            if left >= right:
                continue
            raw = part.text().encode("utf-16-le")
            try:
                content = raw[2 * (left - offset) : 2 * (right - offset)].decode("utf-16-le")
            except UnicodeError as error:
                raise TextEditError(self.tr("请选择完整的字符。")) from error
            previous = self._style_of(part.charFormat())
            for value, fmt in self._restyle(content, previous, family, changes):
                end = left + _units(value)
                updates.append((left, end, fmt))
                left = end
        return updates

    def _native_font(self, face: FontFace) -> pymupdf.Font:
        if face.fingerprint not in self._fonts:
            self._fonts[face.fingerprint] = face.mupdf_font()
        return self._fonts[face.fingerprint]

    def _qt_font(self, style: RunStyle) -> QFont:
        face = style.font
        if face.fingerprint not in _REGISTERED:
            font_id = QFontDatabase.addApplicationFontFromData(QByteArray(face.data))
            if font_id < 0 or face.qt_family not in QFontDatabase.applicationFontFamilies(font_id):
                if font_id >= 0:
                    QFontDatabase.removeApplicationFont(font_id)
                raise TextEditError(
                    self.tr("无法在编辑器中加载字体 {font}。").format(font=face.name)
                )
            _REGISTERED.add(face.fingerprint)
        font = QFont(face.qt_family)
        # Qt quantizes layout pixel size. Scaling the item makes the quantization
        # smaller than a tenth of a point without tying line spacing to screen DPI.
        font.setPixelSize(max(1, round(style.size * _UNITS)))
        font.setBold(face.bold or style.bold)
        font.setItalic(face.italic or style.italic)
        font.setKerning(False)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        font.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
        # MuPDF writes the cmap glyph. Disable locale-dependent Qt substitutions too.
        for feature in ("liga", "clig", "dlig", "hlig", "rlig", "calt", "kern", "locl"):
            font.setFeature(QFont.Tag(feature), 0)
        return font

    def _format(self, style: _Style) -> QTextCharFormat:
        if style not in self._styles:
            self._styles.append(style)
        fmt = QTextCharFormat()
        fmt.setFont(self._qt_font(style.actual))
        fmt.setForeground(QBrush(QColor.fromRgb(style.actual.color)))
        fmt.setFontUnderline(style.actual.underline)
        fmt.setFontStrikeOut(style.actual.strike)
        fmt.setProperty(_STYLE_PROPERTY, self._styles.index(style))
        return fmt

    def _resolve(
        self, text: str, request: FontRequest, *, family: str = "", use_page: bool = True
    ) -> tuple[tuple[str, FontFace], ...]:
        resolver = self._resolver
        if family:
            if self._system_resolver is None:
                self._system_resolver = FontResolver(compact_cff=True)
            resolver = self._system_resolver
        if family or not use_page:
            document, page_index = None, None
        else:
            document, page_index = self._pdf, self._page_no
        try:
            return tuple(
                (run.text, run.face)
                for run in resolver.resolve(text, request, document=document, page_index=page_index)
            )
        except FontResolutionError as error:
            raise TextEditError(str(error)) from error

    def _styled_faces(
        self, text: str, request: FontRequest, family: str
    ) -> tuple[tuple[str, FontFace], ...]:
        def incompatible(faces: tuple[tuple[str, FontFace], ...]) -> bool:
            return any(
                (face.bold and not request.bold) or (face.italic and not request.italic)
                for _, face in faces
            )

        selected = self._resolve(text, request, family=family)
        # A bold or italic outline cannot become regular by undoing a Qt flag.
        if incompatible(selected):
            selected = self._resolve(text, request, use_page=False)
        if incompatible(selected):
            raise TextEditError(self.tr("找不到可用于所选样式的字体字面。"))
        return selected

    def _initialize(self, block: TextBlock | None, paragraph: QTextBlockFormat) -> None:
        cursor = QTextCursor(self.document())
        cursor.setBlockFormat(paragraph)
        if block is None:
            request = FontRequest()
            _, face = self._resolve(" ", request)[0]
            style = _Style(request, RunStyle(face, 12), original=request)
            fmt = self._format(style)
            self.document().setDefaultFont(fmt.font())
            cursor.setCharFormat(fmt)
        else:
            lines = [[(span, _request(span)) for span in line.spans] for line in block.lines]
            characters: dict[FontRequest, set[str]] = {}
            for line in lines:
                for span, request in line:
                    characters.setdefault(request, set()).update(span.text)
            choices = {
                request: {
                    char: face
                    for text, face in self._resolve("".join(sorted(points)), request)
                    for char in text
                }
                for request, points in characters.items()
            }
            for index, line in enumerate(lines):
                if index:
                    cursor.insertBlock(paragraph)
                for span, request in line:
                    for face, content in groupby(span.text, choices[request].__getitem__):
                        style = _Style(
                            request,
                            RunStyle(face, span.size, span.color, request.bold, request.italic),
                            original=request,
                        )
                        first_style = not self._styles
                        fmt = self._format(style)
                        if first_style:
                            self.document().setDefaultFont(fmt.font())
                        cursor.insertText("".join(content), fmt)
        self.setTextCursor(cursor)

    def _layout_top(self, document: QTextDocument) -> float:
        if self._original_baseline is not None:
            layout = document.firstBlock().layout()
            if layout.lineCount():
                line = layout.lineAt(0)
                baseline = layout.position().y() + line.y() + line.ascent()
                return self._original_baseline - baseline / _UNITS
        return self._rect[1]

    def _anchor(self) -> None:
        document = self.document()
        if self._original_baseline is not None:
            document.documentLayout().documentSize()
        self.setPos(self._rect[0], self._layout_top(document))

    def _on_changed(self) -> None:
        if not self._formatting:
            self._refresh.start(0)
            self.changed.emit()
            self.format_changed.emit()

    def _apply_pending_style(self) -> None:
        if not self._composing and not self._pdf.is_closed:
            try:
                self._update_missing_glyphs()
            except TextEditError:
                # The user's text remains editable. The same check will return the
                # error to the controller if the user attempts to commit it.
                pass
            self._anchor()

    def _update_missing_glyphs(self) -> None:
        updates: list[tuple[int, str, _Style]] = []
        block = self.document().firstBlock()
        while block.isValid():
            for fragment in block:
                part = fragment.fragment()
                if not part.isValid():
                    continue
                content, offset = part.text(), part.position()
                key = part.charFormat().property(_STYLE_PROPERTY)
                state = self._style_of(part.charFormat())
                native = self._native_font(state.actual.font)
                if isinstance(key, int) and all(native.has_glyph(ord(char)) for char in content):
                    continue
                for value, face in self._styled_faces(content, state.request, state.family):
                    updates.append(
                        (offset, value, replace(state, actual=replace(state.actual, font=face)))
                    )
                    offset += _units(value)
            block = block.next()
        if not updates:
            return
        self._formatting = True
        cursor = QTextCursor(self.document())
        cursor.joinPreviousEditBlock()
        try:
            for offset, value, style in updates:
                cursor.setPosition(offset)
                cursor.setPosition(offset + _units(value), QTextCursor.MoveMode.KeepAnchor)
                cursor.setCharFormat(self._format(style))
        finally:
            cursor.endEditBlock()
            self._formatting = False

    def positioned_runs(self) -> tuple[PositionedRun, ...]:
        """Read PDF runs directly from the live Qt glyph positions."""
        if self._composing:
            raise TextEditError(self.tr("请先完成输入法选字。"))
        self._update_missing_glyphs()
        self._anchor()
        self.document().documentLayout().documentSize()
        result = []
        block = self.document().firstBlock()
        while block.isValid():
            characters = {}
            utf16 = 0
            for char in block.text():
                characters[utf16] = char
                utf16 += _units(char)
            styled = {}
            for fragment in block:
                part = fragment.fragment()
                if part.isValid():
                    state = self._style_of(part.charFormat())
                    start = part.position() - block.position()
                    for offset in range(start, start + part.length()):
                        styled[offset] = state.actual
            layout = block.layout()
            drawn = set()
            for index in range(layout.lineCount()):
                line = layout.lineAt(index)
                placed: list[tuple[int, PositionedRun]] = []
                for run in line.glyphRuns(line.textStart(), line.textLength(), _GLYPH_FIELDS):
                    family = run.rawFont().familyName()
                    for offset, glyph, position in zip(
                        run.stringIndexes(), run.glyphIndexes(), run.positions(), strict=True
                    ):
                        char, style = characters.get(offset), styled.get(offset)
                        if (
                            char is None
                            or style is None
                            or offset in drawn
                            or family != style.font.qt_family
                            or not glyph
                            or glyph != self._native_font(style.font).has_glyph(ord(char))
                        ):
                            raise TextEditError(self.tr("文字字形与预览不一致，无法安全写入。"))
                        actual = self.mapToParent(layout.position() + position)
                        placed.append((offset, PositionedRun(char, style, actual.x(), actual.y())))
                        drawn.add(offset)
                result.extend(run for _, run in sorted(placed))
            if any(
                offset not in drawn and not char.isspace() for offset, char in characters.items()
            ):
                raise TextEditError(self.tr("有字符无法按预览安全写入。"))
            block = block.next()
        return tuple(result)

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        if not self._composing:
            self._refresh.start(0)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            if not self._composing:
                self.commit_requested.emit()
            event.accept()
        elif event.key() == Qt.Key.Key_Escape and not self._composing:
            self.cancel_requested.emit()
            event.accept()
        else:
            super().keyPressEvent(event)
