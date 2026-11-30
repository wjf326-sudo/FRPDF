"""Select, move, delete and reflow paragraphs in edit mode."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QKeyEvent, QMouseEvent, QPen
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsRectItem

from frpdf.core.text_edit import delete_block, move_block
from frpdf.core.text_model import TextBlock
from frpdf.ui.editor.controller import TextEditingController

logger = logging.getLogger(__name__)
_HANDLE_SIZE = 4.0
_HIT_SIZE = 7.0
_MIN_WIDTH = 18.0


@dataclass(slots=True)
class _Drag:
    action: Literal["move", "left", "right"]
    local: QPointF
    viewport: QPointF
    started: bool = False


class TextBlockTools(QObject):
    """Own the selection outline and apply one operation per completed gesture."""

    def __init__(self, editing: TextEditingController) -> None:
        super().__init__(editing)
        self.editing = editing
        self.view = editing.view
        self._block: TextBlock | None = None
        self._frame: QGraphicsRectItem | None = None
        self._handles: tuple[QGraphicsRectItem, QGraphicsRectItem] | None = None
        self._drag: _Drag | None = None
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)
        self.view.scene_resetting.connect(self.clear)
        self.view.edit_mode_changed.connect(self.clear)
        editing.draft_changed.connect(self.clear)
        editing.add_text_armed_changed.connect(self.clear)
        editing.document_changed.connect(self.clear)

    def clear(self) -> None:
        """Remove selection and abandon an uncommitted gesture."""
        if self._frame is not None and self._frame.scene() is not None:
            self.view.scene().removeItem(self._frame)
        self._block = None
        self._frame = None
        self._handles = None
        self._drag = None

    def _select(self, block: TextBlock) -> None:
        self.clear()
        self._block = block
        blue = QColor("#1768ac")
        pen = QPen(blue, 1.4)
        pen.setCosmetic(True)
        frame = QGraphicsRectItem(self.view.page_item(block.page_no))
        frame.setZValue(4)
        frame.setPen(pen)
        frame.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._frame = frame
        handles = []
        for _ in range(2):
            handle = QGraphicsRectItem(
                -_HANDLE_SIZE, -_HANDLE_SIZE, 2 * _HANDLE_SIZE, 2 * _HANDLE_SIZE, frame
            )
            handle.setPen(pen)
            handle.setBrush(QBrush(QColor("white")))
            handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            handles.append(handle)
        self._handles = handles[0], handles[1]
        self._show(self._bounds(block))

    @staticmethod
    def _bounds(block: TextBlock) -> QRectF:
        return QRectF(QPointF(*block.bbox[:2]), QPointF(*block.bbox[2:]))

    def _show(self, area: QRectF) -> None:
        if self._frame is None or self._handles is None:
            return
        self._frame.setRect(area)
        self._handles[0].setPos(area.left(), area.center().y())
        self._handles[1].setPos(area.right(), area.center().y())

    def selection_control_at(self, point: QPointF) -> bool:
        """Identify text handles and draggable edges before graphic hit testing."""
        return self._action_at(point) is not None

    def _action_at(self, point: QPointF) -> Literal["move", "left", "right"] | None:
        if self._frame is None or self._handles is None:
            return None
        transform = self.view.viewportTransform()
        for key, handle in zip(("left", "right"), self._handles, strict=True):
            center = transform.map(handle.scenePos())
            if max(abs(center.x() - point.x()), abs(center.y() - point.y())) <= _HIT_SIZE:
                return key
        rect = transform.mapRect(self._frame.mapRectToScene(self._frame.rect()))
        if rect.adjusted(-_HIT_SIZE, -_HIT_SIZE, _HIT_SIZE, _HIT_SIZE).contains(point):
            distance = min(
                abs(point.x() - rect.left()),
                abs(point.x() - rect.right()),
                abs(point.y() - rect.top()),
                abs(point.y() - rect.bottom()),
            )
            if distance <= _HIT_SIZE:
                return "move"
        return None

    def _local(self, block: TextBlock, point: QPointF) -> QPointF:
        inverse, _ = self.view.viewportTransform().inverted()
        return self.view.page_item(block.page_no).mapFromScene(inverse.map(point))

    def _drag_to(self, block: TextBlock, drag: _Drag, point: QPointF) -> QRectF:
        delta = self._local(block, point) - drag.local
        area = self._bounds(block)
        if drag.action == "move":
            return area.translated(delta)
        limits = self.view.page_item(block.page_no).rect()
        minimum = min(_MIN_WIDTH, area.width())
        if drag.action == "left":
            area.setLeft(max(limits.left(), min(area.left() + delta.x(), area.right() - minimum)))
        else:
            area.setRight(min(limits.right(), max(area.right() + delta.x(), area.left() + minimum)))
        return area

    def _press(self, event: QMouseEvent) -> bool:
        point = event.position()
        if self._block is not None and (action := self._action_at(point)) is not None:
            self._drag = _Drag(action, self._local(self._block, point), point)
            self.view.setFocus(Qt.FocusReason.MouseFocusReason)
            return True
        hit = self.view.page_point_at(point)
        target = self.view.text_at(*hit) if hit is not None else None
        if target is None or not target.editable:
            self.clear()
        elif self._block != target:
            self._select(target)
        return False

    def _edit_block(self, block: TextBlock, delta: QPointF | None) -> None:
        document = self.view.document
        if document is None or document.is_closed or not self.editing.authorize_edit():
            self._show(self._bounds(block))
            return
        self.clear()
        try:
            if delta is None:
                delete_block(document, block.page_no, block)
            else:
                move_block(document, block.page_no, block, delta.x(), delta.y())
        except (MemoryError, RuntimeError, ValueError) as error:
            logger.debug("无法修改文字块", exc_info=True)
            self.editing.status_message.emit(
                self.tr("无法修改文字块：{reason}").format(reason=error)
            )
            return
        self.editing.document_changed.emit(block.page_no)
        self.editing.status_message.emit(self.tr("已修改文字块"))

    def _mouse(self, event: QMouseEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            return self._press(event)
        block, drag = self._block, self._drag
        if block is None or drag is None:
            return False
        release = (
            kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
        )
        if kind != QEvent.Type.MouseMove and not release:
            return False
        distance = (event.position() - drag.viewport).manhattanLength()
        drag.started = drag.started or distance >= QApplication.startDragDistance()
        area = self._drag_to(block, drag, event.position())
        if not release:
            if drag.started:
                self._show(area)
            return True
        self._drag = None
        old = self._bounds(block)
        if not drag.started or old == area:
            self._show(old)
        elif drag.action == "move":
            self._edit_block(block, area.topLeft() - old.topLeft())
        else:
            self.clear()
            self.editing.resize_block(block, area.getCoords())
        return True

    def eventFilter(self, target: QObject, event: QEvent) -> bool:
        if (
            not self.view.edit_mode
            or self.editing.editor is not None
            or self.editing.add_text_armed
        ):
            return False
        if target is self.view.viewport() and isinstance(event, QMouseEvent):
            return self._mouse(event)
        if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress and self._block:
            if event.key() == Qt.Key.Key_Delete:
                self._edit_block(self._block, None)
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.clear()
                return True
        return super().eventFilter(target, event)
