"""Select and edit page objects through the document's public object APIs."""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QContextMenuEvent, QKeyEvent, QMouseEvent, QPen
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsRectItem, QMenu

from frpdf.core import objects
from frpdf.core.content_stream import PaintKind
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import Rect
from frpdf.ui.editor.block_tools import TextBlockTools
from frpdf.ui.editor.controller import TextEditingController
from frpdf.ui.editor.object_options import (
    ImageChoice,
    choose_image_input,
    choose_image_output,
    write_image_output,
)

logger = logging.getLogger(__name__)
type _Handle = tuple[int, int]
_IMAGES = frozenset({PaintKind.IMAGE, PaintKind.INLINE_IMAGE})
_HANDLES: tuple[_Handle, ...] = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
)
_CURSORS = {
    (-1, -1): Qt.CursorShape.SizeFDiagCursor,
    (1, 1): Qt.CursorShape.SizeFDiagCursor,
    (1, -1): Qt.CursorShape.SizeBDiagCursor,
    (-1, 1): Qt.CursorShape.SizeBDiagCursor,
    (0, -1): Qt.CursorShape.SizeVerCursor,
    (0, 1): Qt.CursorShape.SizeVerCursor,
    (-1, 0): Qt.CursorShape.SizeHorCursor,
    (1, 0): Qt.CursorShape.SizeHorCursor,
    (0, 0): Qt.CursorShape.SizeAllCursor,
}
_NUDGE = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
}
_HIT_SIZE = 7.0
_HANDLE_SIZE = 3.5
_CACHED_PAGES = 6


@dataclass(slots=True)
class _Gesture:
    page_no: int
    origin: QPointF
    viewport_origin: QPointF
    handle: _Handle = (0, 0)
    started: bool = False


@dataclass(frozen=True, slots=True)
class _PageObjects:
    revision: int
    items: tuple[objects.PageObject, ...]
    reason: str | None = None


def _rect(box: Rect) -> QRectF:
    return QRectF(QPointF(*box[:2]), QPointF(*box[2:]))


def _resize(area: QRectF, handle: _Handle, delta: QPointF, proportional: bool) -> QRectF:
    x, y = handle
    if (x, y) == (0, 0):
        return area.translated(delta)
    old_w, old_h = area.width(), area.height()
    min_w, min_h = min(1.0, old_w), min(1.0, old_h)
    width = max(min_w, old_w + x * delta.x())
    height = max(min_h, old_h + y * delta.y())
    if proportional:
        sx, sy = width / old_w, height / old_h
        scale = sx if y == 0 or (x != 0 and abs(sx - 1) >= abs(sy - 1)) else sy
        scale = max(scale, min_w / old_w, min_h / old_h)
        width, height = old_w * scale, old_h * scale
    left = {-1: area.right() - width, 0: area.center().x() - width / 2, 1: area.left()}[x]
    top = {-1: area.bottom() - height, 0: area.center().y() - height / 2, 1: area.top()}[y]
    return QRectF(left, top, width, height)


class ObjectEditingController(QObject):
    """Handle selection, image placement and a single edit per completed gesture."""

    selection_changed = Signal(object)
    document_changed = Signal(object)
    status_message = Signal(str)

    def __init__(self, editing: TextEditingController, text_controls: TextBlockTools) -> None:
        super().__init__(editing)
        self.editing = editing
        self._text_controls = text_controls
        self.view = editing.view
        self._selected: objects.PageObject | None = None
        self._frame: QGraphicsRectItem | None = None
        self._handles: tuple[QGraphicsRectItem, ...] = ()
        self._gesture: _Gesture | None = None
        self._image: ImageChoice | None = None
        self._cursor: Qt.CursorShape | None = None
        self._backgrounds = False
        self._output_directory: Path | None = None
        self._cache: OrderedDict[int, _PageObjects] = OrderedDict()

        self._menu = QMenu(self.view)
        self._menu.setObjectName("pageObjectMenu")
        self._replace_action = self._menu.addAction(self.tr("替换图片…"), self.replace_selected)
        self._replace_action.setObjectName("replaceImageObjectAction")
        self._export_action = self._menu.addAction(self.tr("导出图片…"), self.export_selected)
        self._export_action.setObjectName("exportImageObjectAction")
        self._delete_action = self._menu.addAction(self.tr("删除对象"), self.delete_selected)
        self._delete_action.setObjectName("deletePageObjectAction")

        self.view.set_graphic_hint_provider(self._hint)
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)
        self.view.scene_resetting.connect(self._reset)
        self.view.edit_mode_changed.connect(self._mode_changed)
        self.view.page_changed.connect(self._page_changed)
        self.editing.draft_changed.connect(self.clear)
        self.editing.add_text_armed_changed.connect(self._placing_text)
        self.editing.document_changed.connect(self._reset)

    @property
    def selected(self) -> objects.PageObject | None:
        """Return the current graphic selection."""
        return self._selected

    @property
    def frame(self) -> QGraphicsRectItem | None:
        """Return the selection or temporary placement frame."""
        return self._frame

    @property
    def handles(self) -> tuple[QGraphicsRectItem, ...]:
        """Return the eight graphic resize handles in clockwise order."""
        return self._handles

    def set_show_backgrounds(self, visible: bool) -> None:
        """Expose page-sized images and background rectangles for selection."""
        self._backgrounds = visible
        if self._selected is not None and self._selected.is_background and not visible:
            self.clear()
        self.view.refresh_graphic_hint()

    def set_output_directory(self, directory: Path | None) -> None:
        """Use the configured folder for future image export suggestions."""
        self._output_directory = directory

    def clear(self) -> None:
        """Clear the selection and cancel any uncommitted mouse gesture."""
        self._gesture = None
        self._image = None
        self._set_cursor(None)
        self._menu.hide()
        self._select(None)

    def _reset(self) -> None:
        self._cache.clear()
        self.clear()

    def _mode_changed(self, enabled: bool) -> None:
        if not enabled:
            self.clear()

    def _page_changed(self, index: int) -> None:
        if self._gesture is None and self._selected is not None and self._selected.page_no != index:
            self.clear()

    def _placing_text(self, armed: bool) -> None:
        if armed:
            self.clear()

    def _set_cursor(self, cursor: Qt.CursorShape | None) -> None:
        if cursor == self._cursor:
            return
        self._cursor = cursor
        if cursor is None:
            if not self.editing.add_text_armed:
                self.view.viewport().unsetCursor()
        else:
            self.view.viewport().setCursor(cursor)

    def _inventory(self, index: int) -> _PageObjects:
        document = self.view.document
        if document is None or document.is_closed:
            return _PageObjects(-1, ())
        revision = document.revision(index)
        cached = self._cache.get(index)
        if cached is None or cached.revision != revision:
            try:
                cached = _PageObjects(
                    revision, objects.list_objects(document, index, include_background=True)
                )
            except (MemoryError, RuntimeError, ValueError) as error:
                logger.debug("无法识别图片与图形", exc_info=True)
                cached = _PageObjects(revision, (), str(error))
            self._cache[index] = cached
        self._cache.move_to_end(index)
        if len(self._cache) > _CACHED_PAGES:
            self._cache.popitem(last=False)
        return cached

    def _hit(self, index: int, local: QPointF) -> objects.PageObject | None:
        for item in reversed(self._inventory(index).items):
            if (
                item.visible_bbox is not None
                and (not item.is_background or self._backgrounds)
                and _rect(item.visible_bbox).contains(local)
            ):
                return item
        return None

    def _hint(self, index: int, local: QPointF) -> tuple[Rect | None, str | None]:
        if self._image is not None:
            return None, None
        item = self._hit(index, local)
        if item is None:
            return None, self._inventory(index).reason
        return item.visible_bbox, item.reason

    def _remove_frame(self) -> None:
        if self._frame is not None and self._frame.scene() is not None:
            self.view.scene().removeItem(self._frame)
        self._frame = None
        self._handles = ()

    def _make_frame(self, page_no: int, *, resizing: bool) -> None:
        parent = self.view.page_item(page_no)
        frame = QGraphicsRectItem(parent)
        pen = QPen(QColor("#1768ac"), 1.4)
        pen.setCosmetic(True)
        if not resizing:
            pen.setStyle(Qt.PenStyle.DashLine)
        frame.setPen(pen)
        frame.setZValue(4.5)
        frame.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._frame = frame
        if resizing:
            handles = []
            for _ in _HANDLES:
                handle = QGraphicsRectItem(
                    -_HANDLE_SIZE, -_HANDLE_SIZE, 2 * _HANDLE_SIZE, 2 * _HANDLE_SIZE, frame
                )
                handle.setPen(pen)
                handle.setBrush(QBrush(QColor("white")))
                handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                handles.append(handle)
            self._handles = tuple(handles)

    def _show(self, area: QRectF) -> None:
        if self._frame is None:
            return
        self._frame.setRect(area)
        xs = (area.left(), area.center().x(), area.right())
        ys = (area.top(), area.center().y(), area.bottom())
        for (x, y), handle in zip(_HANDLES, self._handles, strict=False):
            handle.setPos(xs[x + 1], ys[y + 1])

    def _select(self, target: objects.PageObject | None) -> None:
        if target == self._selected and (target is None or self._frame is not None):
            if target is None:
                self._remove_frame()
            return
        self._remove_frame()
        self._selected = target
        if target is not None:
            self._make_frame(target.page_no, resizing=True)
            self._show(_rect(target.bbox))
        self.view.refresh_graphic_hint()
        self.selection_changed.emit(target)

    def _local(self, page_no: int, point: QPointF) -> QPointF:
        inverse, _ = self.view.viewportTransform().inverted()
        return self.view.page_item(page_no).mapFromScene(inverse.map(point))

    def _handle_at(self, point: QPointF) -> _Handle | None:
        transform = self.view.viewportTransform()
        for key, handle in zip(_HANDLES, self._handles, strict=False):
            pos = transform.map(handle.scenePos())
            if max(abs(pos.x() - point.x()), abs(pos.y() - point.y())) <= _HIT_SIZE:
                return key
        return None

    def _mousedown(self, event: QMouseEvent) -> bool:
        hit = self.view.page_point_at(event.position())
        if self._image is not None:
            if hit is not None:
                self._gesture = _Gesture(*hit, event.position())
                self._make_frame(hit[0], resizing=False)
                self._show(QRectF(hit[1], hit[1]))
            return True
        if self._text_controls.selection_control_at(event.position()):
            return False
        target = self._selected
        handle = self._handle_at(event.position())
        if target is not None and handle is not None:
            local = self._local(target.page_no, event.position())
        else:
            if hit is None or self.view.text_at(*hit) is not None:
                self._select(None)
                return False
            index, local = hit
            target = self._hit(index, local)
            if target is None or not target.editable:
                self._select(None)
                reason = target.reason if target else self._inventory(index).reason
                if reason:
                    self.status_message.emit(reason)
                return False
            handle = (0, 0)
            self._select(target)
        self.view.setFocus(Qt.FocusReason.MouseFocusReason)
        self._gesture = _Gesture(target.page_no, local, event.position(), handle)
        return True

    def _image_area(self, gesture: _Gesture, local: QPointF) -> QRectF:
        page = self.view.page_item(gesture.page_no).rect()
        if gesture.started:
            return QRectF(gesture.origin, local).normalized().intersected(page)
        width, height = min(page.width(), 180.0), min(page.height(), 120.0)
        x = min(gesture.origin.x(), page.right() - width)
        y = min(gesture.origin.y(), page.bottom() - height)
        return QRectF(x, y, width, height)

    def _drag(self, event: QMouseEvent, gesture: _Gesture, release: bool) -> bool:
        distance = (event.position() - gesture.viewport_origin).manhattanLength()
        gesture.started |= distance >= QApplication.startDragDistance()
        local = self._local(gesture.page_no, event.position())
        if self._image is not None:
            area = self._image_area(gesture, local)
        elif self._selected is not None:
            # Selecting a new graphic opens the dock and can recenter the page.
            # Use the pointer displacement in one viewport transform.
            delta = local - self._local(gesture.page_no, gesture.viewport_origin)
            area = _resize(
                _rect(self._selected.bbox),
                gesture.handle,
                delta,
                bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
            )
        else:
            return True
        if not release:
            if gesture.started:
                self._show(area)
            return True
        self._gesture = None
        if self._image is not None:
            if not area.isEmpty():
                self._insert(gesture.page_no, area.getCoords())
            else:
                self._remove_frame()
                self.status_message.emit(self.tr("请在页内拖出具有宽度和高度的图片框"))
        elif self._selected is not None:
            if gesture.started and area != _rect(self._selected.bbox):
                self.set_bounds(area.getCoords())
            else:
                self._show(_rect(self._selected.bbox))
        return True

    def _mouse(self, event: QMouseEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            return self._mousedown(event)
        release = (
            kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
        )
        if self._gesture is not None and (kind == QEvent.Type.MouseMove or release):
            return self._drag(event, self._gesture, release)
        if kind == QEvent.Type.MouseMove and not event.buttons():
            handle = self._handle_at(event.position())
            cursor = _CURSORS.get(handle)
            if self._image is not None:
                cursor = Qt.CursorShape.CrossCursor
            elif cursor is None and self._selected is not None:
                hit = self.view.page_point_at(event.position())
                box = self._selected.visible_bbox
                if (
                    hit is not None
                    and hit[0] == self._selected.page_no
                    and box is not None
                    and _rect(box).contains(hit[1])
                    and self.view.text_at(*hit) is None
                ):
                    cursor = _CURSORS[0, 0]
            self._set_cursor(cursor)
        return False

    def _context_menu(self, event: QContextMenuEvent) -> bool:
        if self._image is not None:
            return True
        hit = self.view.page_point_at(QPointF(event.pos()))
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            target = self._selected
        else:
            target = self._hit(*hit) if hit is not None else None
        if target is None or not target.editable:
            self._select(None)
            if target is not None and target.reason:
                self.status_message.emit(target.reason)
                return True
            return False
        self._select(target)
        image = target.kind in _IMAGES
        self._replace_action.setVisible(image)
        self._export_action.setVisible(image)
        self._menu.popup(event.globalPos())
        return True

    def _key(self, event: QKeyEvent) -> bool:
        if event.key() == Qt.Key.Key_Escape and (
            self._selected is not None or self._image is not None
        ):
            self.clear()
            return True
        selected = self._selected
        if selected is None or event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        if event.key() == Qt.Key.Key_Delete:
            self.delete_selected()
            return True
        direction = _NUDGE.get(event.key())
        if direction is None:
            return False
        step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        dx, dy = direction[0] * step, direction[1] * step
        expected = _rect(selected.bbox).translated(dx, dy).getCoords()
        self._apply(
            lambda document: objects.move_object(document, selected, dx, dy),
            lambda: self._matching(selected, expected),
        )
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            not self.view.edit_mode
            or self.editing.editor is not None
            or self.editing.add_text_armed
        ):
            return False
        if watched is self.view.viewport() and isinstance(event, QMouseEvent):
            return self._mouse(event)
        if watched is self.view.viewport() and isinstance(event, QContextMenuEvent):
            return self._context_menu(event)
        if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            return self._key(event)
        if event.type() == QEvent.Type.Leave and self._image is None:
            self._set_cursor(None)
        return super().eventFilter(watched, event)

    def _matching(self, previous: objects.PageObject, target: Rect) -> objects.PageObject | None:
        matches = [
            item
            for item in self._inventory(previous.page_no).items
            if item.kind == previous.kind
            and item.xref == previous.xref
            and item.editable
            and len(item.paints) == len(previous.paints)
            and all(abs(a - b) <= 0.5 for a, b in zip(item.bbox, target, strict=True))
        ]
        return matches[0] if len(matches) == 1 else None

    def _apply(
        self,
        edit: Callable[[PdfDocument], objects.EditResult],
        selection: Callable[[], objects.PageObject | None] | None = None,
    ) -> None:
        document = self.view.document
        if document is None or document.is_closed or not self.editing.authorize_edit():
            if self._selected is not None:
                self._show(_rect(self._selected.bbox))
            return
        try:
            result = edit(document)
        except (MemoryError, RuntimeError, ValueError) as error:
            logger.debug("无法修改页面对象", exc_info=True)
            if self._selected is not None:
                self._show(_rect(self._selected.bbox))
                self.selection_changed.emit(self._selected)
            self.status_message.emit(self.tr("无法修改对象：{reason}").format(reason=error))
            return
        if result.pages:
            self._cache.clear()
            self.document_changed.emit(result.pages)
            self._select(selection() if selection is not None else None)
            message = " ".join(result.warnings) if result.warnings else self.tr("已修改对象")
            self.status_message.emit(message)

    def set_bounds(self, bounds: Rect) -> None:
        """Set the selected object's displayed X, Y, width and height atomically."""
        selected = self._selected
        if selected is not None:
            self._apply(
                lambda document: objects.set_object_bounds(document, selected, bounds),
                lambda: self._matching(selected, bounds),
            )

    def delete_selected(self) -> None:
        """Delete the selected object with regular document history."""
        selected = self._selected
        if selected is not None:
            self._apply(lambda document: objects.delete_object(document, selected))

    def _image_items(self, index: int) -> list[objects.PageObject]:
        return [item for item in self._inventory(index).items if item.kind in _IMAGES]

    def _image_at_rank(self, index: int, rank: int) -> objects.PageObject | None:
        items = self._image_items(index)
        candidate = items[rank] if 0 <= rank < len(items) else None
        return candidate if candidate is not None and candidate.editable else None

    def replace_selected(self) -> None:
        """Pick a new image, placement policy and confirmed sharing scope."""
        document, selected = self.view.document, self._selected
        if document is None or selected is None or selected.kind not in _IMAGES:
            return
        try:
            sharing = objects.image_sharing(document, selected)
            choice = choose_image_input(
                self.view.window(),
                replacement=True,
                shared=sharing.is_shared,
                can_replace_all=sharing.can_replace_all,
            )
            if choice is None or self.view.document is not document or self._selected != selected:
                return
            rank = self._image_items(selected.page_no).index(selected)
        except (OSError, RuntimeError, ValueError) as error:
            self.status_message.emit(self.tr("无法替换图片：{reason}").format(reason=error))
            return
        self._apply(
            lambda pdf: objects.replace_image(
                pdf, selected, choice.data, fit=choice.fit, shared=choice.shared
            ),
            lambda: self._image_at_rank(selected.page_no, rank),
        )

    def export_selected(self) -> None:
        """Export the original encoded image or a lossless decoded image."""
        document, selected = self.view.document, self._selected
        if document is None or selected is None or selected.kind not in _IMAGES:
            return
        try:
            asset = objects.extract_image(document, selected)
            source = document.path
            target = choose_image_output(
                self.view.window(), asset, source=source, output_directory=self._output_directory
            )
            if target is not None:
                write_image_output(Path(target), asset)
                self.status_message.emit(self.tr("已导出图片"))
        except (OSError, RuntimeError, ValueError) as error:
            self.status_message.emit(self.tr("无法导出图片：{reason}").format(reason=error))

    def choose_insertion(self) -> bool:
        """Choose and arm an image to place on the next page click or drag."""
        document = self.view.document
        if document is None or document.is_closed or document.is_read_only:
            return False
        try:
            choice = choose_image_input(self.view.window())
        except (OSError, ValueError) as error:
            self.status_message.emit(self.tr("无法读取图片：{reason}").format(reason=error))
            return False
        if choice is None or self.view.document is not document or not self.editing.commit():
            return False
        self.editing.set_add_text_armed(False)
        self.clear()
        self._image = choice
        self._set_cursor(Qt.CursorShape.CrossCursor)
        self.view.setFocus(Qt.FocusReason.OtherFocusReason)
        self.status_message.emit(self.tr("点击页面放置图片，也可拖出图片框。按 Esc 取消。"))
        return True

    def _insert(self, page_no: int, bounds: Rect) -> None:
        image = self._image
        if image is None:
            return
        self.clear()
        rank = len(self._image_items(page_no))
        self._apply(
            lambda document: objects.insert_image(
                document, page_no, bounds, image.data, fit=image.fit
            ),
            lambda: self._image_at_rank(page_no, rank),
        )
