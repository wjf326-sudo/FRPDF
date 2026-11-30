"""Page thumbnails generated on the UI thread as they become visible."""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QMimeData,
    QModelIndex,
    QPoint,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QHideEvent,
    QIcon,
    QImage,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from frpdf.core.document import PdfDocument

logger = logging.getLogger(__name__)

_ICON_SIZE = QSize(106, 122)
_ROW_HEIGHT = 152
_CACHE_LIMIT = 64
_BATCH_SIZE = 2
_BATCH_INTERVAL_MS = 16
_MAX_PIXEL_RATIO = 4.0
_ROOT_INDEX = QModelIndex()
_PAGE_DRAG_FORMAT = "application/x-frpdf-thumbnail-pages"
_DRAG_SCROLL_MARGIN = 32
_DRAG_SCROLL_STEP = 16
_DRAG_SCROLL_INTERVAL_MS = 24


@dataclass(frozen=True, slots=True)
class _Thumbnail:
    revision: int
    pixel_ratio: float
    icon: QIcon | None


class ThumbnailModel(QAbstractListModel):
    """Expose page numbers immediately and thumbnails after rendering."""

    def __init__(self, view: QListView) -> None:
        super().__init__(view)
        self._document: PdfDocument | None = None
        self._page_count = 0
        self._cache: OrderedDict[int, _Thumbnail] = OrderedDict()

    def rowCount(self, parent: QModelIndex = _ROOT_INDEX) -> int:
        return 0 if parent.isValid() else self._page_count

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else flags

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        row = index.row()
        if not index.isValid() or not 0 <= row < self._page_count:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return str(row + 1)
        if role in (Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.ToolTipRole):
            return self.tr("第 {page} 页").format(page=row + 1)
        if role == Qt.ItemDataRole.DecorationRole:
            thumbnail = self._cache.get(row)
            return thumbnail.icon if thumbnail is not None else None
        return None

    def set_document(self, document: PdfDocument | None) -> None:
        """Discard cached images and switch the model's non-owning document reference."""
        page_count = document.page_count if document is not None else 0
        self.beginResetModel()
        self._document = document
        self._page_count = page_count
        self._cache.clear()
        self.endResetModel()

    def render_batch(self, rows: list[int], pixel_ratio: float) -> bool:
        """Render up to one batch of missing thumbnails and report remaining work."""
        document = self._document
        if document is None:
            return False

        jobs: list[tuple[int, int]] = []
        for row in rows:
            revision = document.revision(row)
            previous = self._cache.get(row)
            if previous is not None and (previous.revision, previous.pixel_ratio) == (
                revision,
                pixel_ratio,
            ):
                self._cache.move_to_end(row)
            else:
                jobs.append((row, revision))

        for row, revision in jobs[:_BATCH_SIZE]:
            icon = self._render_thumbnail(document, row, pixel_ratio)
            self._cache[row] = _Thumbnail(revision, pixel_ratio, icon)
            self._cache.move_to_end(row)
            if len(self._cache) > max(_CACHE_LIMIT, len(rows)):
                removed, _ = self._cache.popitem(last=False)
                self._decoration_changed(removed)
            self._decoration_changed(row)
        return len(jobs) > _BATCH_SIZE

    def _decoration_changed(self, row: int) -> None:
        index = self.index(row, 0)
        self.dataChanged.emit(index, index, [int(Qt.ItemDataRole.DecorationRole)])

    @staticmethod
    def _render_thumbnail(document: PdfDocument, row: int, pixel_ratio: float) -> QIcon | None:
        try:
            width, height = document.page_size(row)
            scale = min(_ICON_SIZE.width() / width, _ICON_SIZE.height() / height) * pixel_ratio
            raster = document.render(row, scale)
            image = QImage(
                raster.samples,
                raster.width,
                raster.height,
                raster.stride,
                QImage.Format.Format_RGB888,
            )
            pixmap = QPixmap.fromImage(image)
            if pixmap.isNull():
                raise RuntimeError("empty page raster")
        except (RuntimeError, ValueError, MemoryError, ZeroDivisionError):
            logger.exception("无法生成第 %s 页的缩略图", row + 1)
            return None
        pixmap.setDevicePixelRatio(pixel_ratio)
        icon = QIcon(pixmap)
        icon.addPixmap(pixmap, QIcon.Mode.Selected)
        return icon


class _ThumbnailDelegate(QStyledItemDelegate):
    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().initStyleOption(option, index)
        option.decorationPosition = QStyleOptionViewItem.Position.Top
        option.decorationAlignment = Qt.AlignmentFlag.AlignHCenter
        option.displayAlignment = Qt.AlignmentFlag.AlignHCenter
        option.showDecorationSelected = True

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(_ICON_SIZE.width() + 16, _ROW_HEIGHT)


class ThumbnailPanel(QListView):
    """Show and select thumbnail rows with small, viewport-prioritized batches."""

    page_requested = Signal(int)
    order_requested = Signal(tuple, int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("thumbnailList")
        self.setAccessibleName(self.tr("页面缩略图"))
        self.setUniformItemSizes(True)
        self.setIconSize(_ICON_SIZE)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setItemDelegate(_ThumbnailDelegate(self))
        self._selecting = False
        self._drag_rows: tuple[int, ...] = ()
        self._drop_position: QPoint | None = None
        self._drag_scroll = QTimer(self)
        self._drag_scroll.setInterval(_DRAG_SCROLL_INTERVAL_MS)
        self._drag_scroll.timeout.connect(self._scroll_drag)
        self.set_reorder_enabled(False)
        self._model = ThumbnailModel(self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_BATCH_INTERVAL_MS)
        self._timer.timeout.connect(self._render_visible)
        self.setModel(self._model)
        self.selectionModel().currentChanged.connect(self._selection_changed)
        self.verticalScrollBar().valueChanged.connect(self._schedule_render)

    def set_document(self, document: PdfDocument | None) -> None:
        """Reset the thumbnails before the previous document is released."""
        self._timer.stop()
        self._drag_rows = ()
        self._clear_drop()
        self._selecting = True
        try:
            self._model.set_document(document)
        finally:
            self._selecting = False
        self._schedule_render()

    def selected_pages(self) -> tuple[int, ...]:
        """Return the selected page indexes in document order."""
        return tuple(sorted(index.row() for index in self.selectedIndexes()))

    def set_reorder_enabled(self, enabled: bool) -> None:
        """Enable moving pages within the current thumbnail list."""
        self.setDragEnabled(enabled)
        self.viewport().setAcceptDrops(enabled)
        if not enabled:
            self._drag_rows = ()
            self._clear_drop()

    def set_current_page(self, row: int) -> None:
        """Follow the reader's current page without emitting navigation back to it."""
        index = self._model.index(row, 0)
        if not index.isValid() or index == self.currentIndex():
            return
        self._selecting = True
        try:
            self.setCurrentIndex(index)
            self.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        finally:
            self._selecting = False
        self._schedule_render()

    def _selection_changed(self, current: QModelIndex, previous: QModelIndex) -> None:
        if not self._selecting and current.isValid():
            self.page_requested.emit(current.row())
        self._schedule_render()

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        if not self.dragEnabled() or not supported_actions & Qt.DropAction.MoveAction:
            return
        self._drag_rows = self.selected_pages()
        if not self._drag_rows:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_PAGE_DRAG_FORMAT, b"1")
        drag.setMimeData(mime)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._drag_rows = ()
            self._clear_drop()

    def _accepts_reorder(self, event: QDropEvent) -> bool:
        return (
            self.dragEnabled()
            and bool(self._drag_rows)
            and event.source() is self
            and event.mimeData().hasFormat(_PAGE_DRAG_FORMAT)
            and bool(event.possibleActions() & Qt.DropAction.MoveAction)
        )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self.dragMoveEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if not self._accepts_reorder(event):
            self._clear_drop()
            event.ignore()
            return
        self._drop_position = event.position().toPoint()
        if self._drag_scroll_delta():
            if not self._drag_scroll.isActive():
                self._drag_scroll.start()
        else:
            self._drag_scroll.stop()
        self.viewport().update()
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._clear_drop()
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        self._clear_drop()
        if not self._accepts_reorder(event):
            event.ignore()
            return
        rows = self._drag_rows
        gap = self._destination_gap(event.position().toPoint())
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()
        self.order_requested.emit(rows, gap)

    def _clear_drop(self) -> None:
        self._drag_scroll.stop()
        if self._drop_position is not None:
            self._drop_position = None
            self.viewport().update()

    def _drag_scroll_delta(self) -> int:
        if self._drop_position is None:
            return 0
        y = self._drop_position.y()
        margin = min(_DRAG_SCROLL_MARGIN, self.viewport().height() // 3)
        scroll = self.verticalScrollBar()
        if y < margin and scroll.value() > scroll.minimum():
            return -_DRAG_SCROLL_STEP
        if y >= self.viewport().height() - margin and scroll.value() < scroll.maximum():
            return _DRAG_SCROLL_STEP
        return 0

    def _scroll_drag(self) -> None:
        delta = self._drag_scroll_delta()
        if not delta:
            self._drag_scroll.stop()
            return
        scroll = self.verticalScrollBar()
        scroll.setValue(scroll.value() + delta)
        self.viewport().update()

    def _destination_gap(self, position: QPoint) -> int:
        x = self.viewport().rect().center().x()
        index = self.indexAt(QPoint(x, position.y()))
        if not index.isValid():
            return self._model.rowCount()
        return index.row() + int(position.y() > self.visualRect(index).center().y())

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._drop_position is None or not self._model.rowCount():
            return
        gap = self._destination_gap(self._drop_position)
        end = gap == self._model.rowCount()
        row_rect = self.visualRect(self._model.index(gap - 1 if end else gap, 0))
        viewport = self.viewport()
        y = row_rect.bottom() if end else row_rect.top()
        y = max(1, min(y, viewport.height() - 2))
        with QPainter(viewport) as painter:
            painter.setPen(QPen(self.palette().highlight().color(), 2))
            painter.drawLine(4, y, viewport.width() - 4, y)

    def _schedule_render(self) -> None:
        if self.isVisible() and self._model.rowCount() and not self._timer.isActive():
            self._timer.start()

    def _render_visible(self) -> None:
        if not self.isVisible():
            return
        count = self._model.rowCount()
        viewport = self.viewport().rect()
        if not count or viewport.isEmpty():
            return
        x = viewport.center().x()
        first = self.indexAt(QPoint(x, viewport.top())).row()
        if first < 0:
            return
        last = self.indexAt(QPoint(x, viewport.bottom())).row()
        # In the one-column list, only the area below the last row can be empty.
        last = count - 1 if last < 0 else last
        current = self.currentIndex().row()
        rows = list(range(first, last + 1))
        if first <= current <= last:
            rows.remove(current)
            rows.insert(0, current)
        rows.extend(row for row in (first - 1, last + 1) if 0 <= row < count)
        if self._model.render_batch(rows, min(self.devicePixelRatioF(), _MAX_PIXEL_RATIO)):
            self._schedule_render()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._schedule_render()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._timer.stop()
        self._clear_drop()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._schedule_render()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._schedule_render()
        return result
