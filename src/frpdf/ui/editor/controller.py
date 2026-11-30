"""Attach a transient text draft and its redacted background to the page view."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from math import isfinite
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsPixmapItem, QGraphicsRectItem

from frpdf.core.document import RenderedImage
from frpdf.core.fonts import FontResolver
from frpdf.core.geometry import Rect
from frpdf.core.text_edit import TextEditError, add_text, check_text_edit_page, replace_block
from frpdf.core.text_model import TextBlock
from frpdf.ui.editor.signature_warning import SignatureWarning
from frpdf.ui.viewer.page_view import PageView

if TYPE_CHECKING:
    from frpdf.ui.editor.text_block_editor import TextBlockEditor

logger = logging.getLogger(__name__)
_DEFAULT_WIDTH = 180.0
_DEFAULT_HEIGHT = 42.0
_MIN_WIDTH = 24.0
_MIN_HEIGHT = 20.0


@dataclass(frozen=True, slots=True)
class _TextDraft:
    page_no: int
    block: TextBlock | None


@dataclass(slots=True)
class _Placement:
    page_no: int
    start: QPointF
    viewport_start: QPointF
    dragging: bool = False


class TextEditingController(QObject):
    """Manage the editor items that live only for the current draft."""

    draft_changed = Signal(object)
    document_changed = Signal(int)
    status_message = Signal(str)
    add_text_armed_changed = Signal(bool)

    def __init__(self, view: PageView) -> None:
        super().__init__(view)
        self.view = view
        self._signature_warning = SignatureWarning(view)
        # An embedded face or a bundled fallback can open without scanning the system.
        self.opening_fonts = FontResolver(system_fonts=(), compact_cff=True)
        self._editor: TextBlockEditor | None = None
        self._overflowed = False
        self._background: QGraphicsPixmapItem | None = None
        self._draft: _TextDraft | None = None
        self._draft_frame: QGraphicsRectItem | None = None
        self._add_text_armed = False
        self._placement: _Placement | None = None
        self._placement_outline: QGraphicsRectItem | None = None
        view.text_edit_requested.connect(self.open_block)
        view.scene_resetting.connect(self.cancel)
        view.installEventFilter(self)
        view.viewport().installEventFilter(self)

    @property
    def editor(self) -> TextBlockEditor | None:
        """Return the in-place editor while a draft is open."""
        return self._editor

    @property
    def add_text_armed(self) -> bool:
        """Whether the next page gesture will place a new text box."""
        return self._add_text_armed

    def authorize_edit(self) -> bool:
        """Confirm the impact of a document rewrite on its signatures."""
        document = self.view.document
        if document is None or document.is_closed:
            return False
        allowed = self._signature_warning.allow_edit(document)
        return allowed and self.view.document is document and not document.is_closed

    def set_add_text_armed(self, active: bool) -> None:
        """Start or cancel the single-use text-box placement gesture."""
        if active == self._add_text_armed:
            return
        if active:
            document = self.view.document
            if document is None or document.is_closed or document.is_read_only or not self.commit():
                self.add_text_armed_changed.emit(False)
                return
        self._add_text_armed = active
        if active:
            self.view.setFocus(Qt.FocusReason.OtherFocusReason)
            self.view.viewport().setCursor(Qt.CursorShape.CrossCursor)
            self.status_message.emit(self.tr("点击页面或拖出文字框。按 Esc 取消。"))
        else:
            self._placement = None
            if self._placement_outline is not None:
                self.view.scene().removeItem(self._placement_outline)
                self._placement_outline = None
            self.view.viewport().unsetCursor()
        self.add_text_armed_changed.emit(active)

    def _frame(self, page_index: int, rect: QRectF) -> QGraphicsRectItem:
        item = QGraphicsRectItem(rect, self.view.page_item(page_index))
        pen = QPen(QColor("#1768ac"), 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        item.setPen(pen)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        item.setZValue(4)
        return item

    def _background_item(self, page_index: int, raster: RenderedImage) -> QGraphicsPixmapItem:
        image = QImage(
            raster.samples, raster.width, raster.height, raster.stride, QImage.Format.Format_RGB888
        )
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            raise ValueError(self.tr("无法显示编辑背景"))
        parent = self.view.page_item(page_index)
        item = QGraphicsPixmapItem(pixmap, parent)
        rect = parent.rect()
        item.setTransform(
            QTransform.fromScale(rect.width() / pixmap.width(), rect.height() / pixmap.height())
        )
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        item.setZValue(4)
        return item

    def open_block(self, block: TextBlock, point: QPointF) -> None:
        """Show the text editor over an independently redacted page raster."""
        document = self.view.document
        if document is None or document.is_closed:
            return
        if block.reason:
            self.status_message.emit(self.tr("此段文字只读：{reason}").format(reason=block.reason))
            return
        if not self.commit() or not self.authorize_edit():
            return
        self._start_editor(block.page_no, block.bbox, point, block)

    def open_new(self, page_index: int, rect: Rect) -> None:
        """Open an empty draft in the supplied displayed page rectangle."""
        document = self.view.document
        if document is None or document.is_closed or not self.commit():
            return
        self.set_add_text_armed(False)
        try:
            check_text_edit_page(document, page_index)
            area = self._page_area(page_index, rect)
        except (IndexError, ValueError, RuntimeError) as error:
            self.status_message.emit(self.tr("无法新增文本框：{reason}").format(reason=error))
            return
        if not self.authorize_edit():
            return
        bounds = (area.left(), area.top(), area.right(), area.bottom())
        self._start_editor(page_index, bounds, area.topLeft())

    def resize_block(self, block: TextBlock, rect: Rect) -> bool:
        """Reflow a paragraph at the requested width and commit one resize edit."""
        document = self.view.document
        if document is None or document.is_closed:
            return False
        if block.reason:
            self.status_message.emit(self.tr("此段文字只读：{reason}").format(reason=block.reason))
            return False
        if not self.commit():
            return False
        try:
            area = self._page_area(block.page_no, rect)
            if (area.left(), area.right()) == (block.bbox[0], block.bbox[2]):
                return True
            if not self.authorize_edit():
                return False
            bounds = (area.left(), area.top(), area.right(), area.bottom())
            self._start_editor(block.page_no, bounds, area.topLeft(), block)
            if self._editor is None:
                return False
            self._editor.reflow_source_lines()
            self._editor.document().setModified(True)
        except (IndexError, ValueError, RuntimeError, MemoryError) as error:
            logger.debug("无法调整段落宽度", exc_info=True)
            self.status_message.emit(self.tr("无法调整段落宽度：{reason}").format(reason=error))
            return False
        return self.commit()

    def _page_area(self, page_index: int, rect: Rect) -> QRectF:
        if not all(isfinite(value) for value in rect):
            raise TextEditError(self.tr("文字框的位置无效。"))
        page = self.view.page_item(page_index).rect()
        area = QRectF(QPointF(*rect[:2]), QPointF(*rect[2:])).normalized().intersected(page)
        if area.isEmpty():
            raise TextEditError(self.tr("文字框必须位于页面内。"))
        return area

    def _start_editor(
        self, page_index: int, rect: Rect, point: QPointF, block: TextBlock | None = None
    ) -> None:
        from frpdf.core.text_edit import render_edit_background
        from frpdf.ui.editor.text_block_editor import TextBlockEditor

        document = self.view.document
        if document is None or document.is_closed:
            return
        try:
            if block is not None:
                # Reuse the verified 144 DPI background at ordinary zoom.
                scale = max(2.0, self.view.page_raster_scale(page_index))
                raster = render_edit_background(document, page_index, block, scale)
                self._background = self._background_item(page_index, raster)
            editor = TextBlockEditor(block, rect, self.opening_fonts, document, page_index, None)
            editor.setParentItem(self.view.page_item(page_index))
        except (MemoryError, RuntimeError, ValueError) as error:
            self.cancel()
            logger.debug("无法打开文字编辑器", exc_info=True)
            message = (
                self.tr("无法新增文本框：{reason}")
                if block is None
                else self.tr("无法编辑该段落：{reason}")
            )
            self.status_message.emit(message.format(reason=error))
            return
        self._editor = editor
        self._draft = _TextDraft(page_index, block)
        if block is None or rect != block.bbox:
            self._draft_frame = self._frame(
                page_index, QRectF(QPointF(*rect[:2]), QPointF(*rect[2:]))
            )
        editor.setZValue(5)
        editor.cancel_requested.connect(self.cancel)
        editor.commit_requested.connect(self.commit)
        editor.changed.connect(self._check_draft_fit)
        self.view.setFocus(Qt.FocusReason.MouseFocusReason)
        editor.begin_at(point)
        self.view.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        QApplication.inputMethod().update(Qt.InputMethodQuery.ImQueryAll)
        self.view.prioritize_editor_frame()
        self.draft_changed.emit(editor)

    def _check_draft_fit(self) -> None:
        editor = self._editor
        if editor is None or editor.composing:
            return
        overflow = editor.document().isModified() and not editor.fits_frame()
        if overflow == self._overflowed:
            return
        self._overflowed = overflow
        if overflow:
            self.status_message.emit(self.tr("文字超出原区域。可使用“缩小字号以适应”。"))
        else:
            self.status_message.emit(self.tr("文字已适应编辑区域"))

    def _placement_rect(self, placement: _Placement, point: QPointF) -> QRectF:
        page = self.view.page_item(placement.page_no)
        inverse, invertible = self.view.viewportTransform().inverted()
        if not invertible:
            return QRectF()
        local = page.mapFromScene(inverse.map(point))
        bounds = page.rect()
        end = QPointF(
            max(bounds.left(), min(local.x(), bounds.right())),
            max(bounds.top(), min(local.y(), bounds.bottom())),
        )
        area = QRectF(placement.start, end).normalized()
        if not area.isEmpty():
            return area
        default = self._default_placement(placement)
        return QRectF(
            area.left() if area.width() else default.left(),
            area.top() if area.height() else default.top(),
            area.width() or default.width(),
            area.height() or default.height(),
        )

    def _default_placement(self, placement: _Placement) -> QRectF:
        bounds = self.view.page_item(placement.page_no).rect()
        width = min(
            bounds.width(), _DEFAULT_WIDTH, max(_MIN_WIDTH, bounds.right() - placement.start.x())
        )
        height = min(
            bounds.height(),
            _DEFAULT_HEIGHT,
            max(_MIN_HEIGHT, bounds.bottom() - placement.start.y()),
        )
        x = min(placement.start.x(), bounds.right() - width)
        y = min(placement.start.y(), bounds.bottom() - height)
        return QRectF(x, y, width, height)

    def _place_text(self, event: QMouseEvent) -> bool:
        kind = event.type()
        if (
            kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            if hit := self.view.page_point_at(event.position()):
                index, local = hit
                self._placement = _Placement(index, local, event.position())
            return True

        placement = self._placement
        if kind not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            return False
        if kind == QEvent.Type.MouseButtonRelease and event.button() != Qt.MouseButton.LeftButton:
            return False
        if placement is None:
            return True
        movement = (event.position() - placement.viewport_start).manhattanLength()
        placement.dragging = placement.dragging or movement >= QApplication.startDragDistance()
        area = self._placement_rect(placement, event.position())
        if kind == QEvent.Type.MouseButtonRelease:
            if not placement.dragging or area.isEmpty():
                area = self._default_placement(placement)
            self.open_new(placement.page_no, (area.left(), area.top(), area.right(), area.bottom()))
        elif placement.dragging:
            if self._placement_outline is None:
                self._placement_outline = self._frame(placement.page_no, area)
            else:
                self._placement_outline.setRect(area)
        return True

    def eventFilter(self, target: QObject, event: QEvent) -> bool:
        if self._add_text_armed:
            if (
                isinstance(event, QKeyEvent)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape
            ):
                self.cancel()
                self.status_message.emit(self.tr("已取消新增文本框"))
                return True
            if target is self.view.viewport() and isinstance(event, QMouseEvent):
                return self._place_text(event)
        editor = self._editor
        if (
            editor is not None
            and target is self.view.viewport()
            and isinstance(event, QMouseEvent)
            and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            inverse, invertible = self.view.viewportTransform().inverted()
            if invertible and not editor.contains(
                editor.mapFromScene(inverse.map(event.position()))
            ):
                return not self.commit()
        return super().eventFilter(target, event)

    def commit(self) -> bool:
        """Write the current layout as one PDF edit, retaining failed drafts."""
        editor, draft, document = self._editor, self._draft, self.view.document
        if editor is None:
            return True
        if draft is None or document is None or document.is_closed:
            return False
        if editor.composing:
            QApplication.inputMethod().commit()
            if editor.composing:
                self.status_message.emit(self.tr("请先完成输入法选字。"))
                return False
        text = editor.text().strip()
        if not editor.document().isModified() or (draft.block is None and not text):
            self.cancel()
            return True
        try:
            runs = editor.positioned_runs() if text else ()
            overflow = not editor.fits_frame() if text else False
            if draft.block is None:
                add_text(document, draft.page_no, runs)
            else:
                replace_block(document, draft.page_no, draft.block, runs)
        except (RuntimeError, ValueError, MemoryError) as error:
            logger.debug("无法提交文字草稿", exc_info=True)
            self.status_message.emit(self.tr("无法应用文字更改：{reason}").format(reason=error))
            return False
        self.cancel()
        self.document_changed.emit(draft.page_no)
        self.status_message.emit(
            self.tr("已应用文字更改，文字超出原区域") if overflow else self.tr("已应用文字更改")
        )
        return True

    def cancel(self) -> None:
        """Discard the draft without making an operation on the PDF."""
        self.set_add_text_armed(False)
        editor, background, frame = self._editor, self._background, self._draft_frame
        self._editor = None
        self._background = None
        self._draft = None
        self._draft_frame = None
        self._overflowed = False
        if editor is not None:
            QApplication.inputMethod().reset()
            editor.stop()
        for item in (editor, background, frame):
            if item is not None and item.scene() is not None:
                item.scene().removeItem(item)
        if editor is not None:
            editor.deleteLater()
            self.view.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
            self.draft_changed.emit(None)
