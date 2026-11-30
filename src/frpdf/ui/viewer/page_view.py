"""Continuous PDF page view with lazy, bounded rasterization."""

from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable
from math import isfinite, sqrt

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QHelpEvent,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QToolTip,
    QWidget,
)

from frpdf.core.document import PdfDocument, Rect
from frpdf.core.geometry import display_scale
from frpdf.core.text_edit import select_lines
from frpdf.core.text_model import TextBlock, block_at, page_edit_reason

logger = logging.getLogger(__name__)

_PAGE_GAP = 18.0
_MARGIN = 16.0
_MIN_ZOOM = 0.1
_MAX_ZOOM = 8.0
_ZOOM_STEP = 1.2
_CACHE_BYTES = 128 * 1024 * 1024
_MAX_RASTER_PIXELS = 16_000_000
_MAX_RASTER_SIDE = 8_192
_RENDER_QUALITY_SCALE = {"performance": 0.75, "balanced": 1.0, "high": 1.5}

type _RenderKey = tuple[int, float, int]
type _GraphicHint = Callable[[int, QPointF], tuple[Rect | None, str | None]]


class PageView(QGraphicsView):
    """Display the pages at their PDF point sizes, in reading order."""

    page_changed = Signal(int)
    zoom_changed = Signal(float)
    render_failed = Signal(int, str)
    text_edit_requested = Signal(object, QPointF)
    edit_mode_changed = Signal(bool)
    scene_resetting = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._document: PdfDocument | None = None
        self._page_index = -1
        self._zoom = 1.0
        self._render_quality = "balanced"
        self._placing = False
        self._pages: list[QGraphicsRectItem] = []
        self._tops: list[float] = []
        self._bottoms: list[float] = []
        self._displayed: dict[int, tuple[_RenderKey, QGraphicsPixmapItem]] = {}
        self._cache: OrderedDict[_RenderKey, QPixmap] = OrderedDict()
        self._cached_bytes = 0
        self._failed: dict[int, _RenderKey] = {}
        self._search_matches: dict[int, list[Rect]] = {}
        self._search_overlays: dict[int, list[QGraphicsPathItem]] = {}
        self._active_match: tuple[int, Rect] | None = None
        self._edit_mode = False
        self._edit_outline: QGraphicsRectItem | None = None
        self._hover_objects: tuple[int, int, tuple[Rect, ...]] | None = None
        self._graphic_hint_provider: _GraphicHint | None = None
        self._editor_frame_pending = False
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_visible)

        self.setScene(QGraphicsScene(self))
        self._update_background_brush()
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    @property
    def document(self) -> PdfDocument | None:
        """Return the PDF currently shown by the view."""
        return self._document

    @property
    def page_index(self) -> int:
        """Return the active zero-based page, or -1 for the empty view."""
        return self._page_index

    @property
    def zoom(self) -> float:
        """Return the logical zoom multiplier, where 1.0 is actual size."""
        return self._zoom

    @property
    def render_quality(self) -> str:
        """Return the current screen-raster sampling preset."""
        return self._render_quality

    def set_render_quality(self, quality: str) -> None:
        """Refresh page bitmaps for the selected sampling preset without relayout."""
        if quality not in _RENDER_QUALITY_SCALE:
            raise ValueError(self.tr("未知的渲染质量"))
        if quality != self._render_quality:
            self._render_quality = quality
            self._schedule_render()

    def _update_background_brush(self) -> None:
        palette = self.palette()
        color = (
            palette.dark().color()
            if palette.window().color().lightness() < 128
            else QColor("#e5e9ef")
        )
        self.setBackgroundBrush(color)

    def set_document(self, document: PdfDocument | None, *, refresh: bool = False) -> None:
        """Switch the view to a document without taking ownership of its handle."""
        if document is self._document and not refresh:
            return
        sizes = (
            [] if document is None else [document.page_size(i) for i in range(document.page_count)]
        )
        self._render_timer.stop()
        self._placing = True
        try:
            self.scene_resetting.emit()
            self._document = document
            self._edit_outline = None
            self._hover_objects = None
            self._editor_frame_pending = False
            self.scene().clear()
            self._pages.clear()
            self._tops.clear()
            self._bottoms.clear()
            self._displayed.clear()
            self._cache.clear()
            self._cached_bytes = 0
            self._failed.clear()
            self._search_matches.clear()
            self._search_overlays.clear()
            self._active_match = None

            width = max((w for w, _ in sizes), default=0.0)
            y = 0.0
            pen = QPen(QColor("#c9cfd8"))
            pen.setCosmetic(True)
            for page_width, page_height in sizes:
                item = self.scene().addRect(
                    QRectF(0.0, 0.0, page_width, page_height), pen, QColor("#ffffff")
                )
                item.setPos((width - page_width) / 2.0, y)
                self._pages.append(item)
                self._tops.append(y)
                self._bottoms.append(y + page_height)
                y += page_height + _PAGE_GAP
            height = self._bottoms[-1] if self._bottoms else 0.0
            self.scene().setSceneRect(-_MARGIN, -_MARGIN, width + 2 * _MARGIN, height + 2 * _MARGIN)
            self._set_transform()
            self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        finally:
            self._placing = False
        if self._pages:
            self.goto_page(0)
        else:
            self._set_page_index(-1)

    def goto_page(self, page_index: int) -> None:
        """Scroll to the page, clamping its number to the document bounds."""
        if not self._pages:
            return
        index = min(max(page_index, 0), len(self._pages) - 1)
        page = self._pages[index].sceneBoundingRect()
        self._placing = True
        try:
            top = self.mapFromScene(QPointF(page.center().x(), self._tops[index] - _MARGIN))
            horizontal = self.horizontalScrollBar()
            vertical = self.verticalScrollBar()
            horizontal.setValue(horizontal.value() + top.x() - self.viewport().width() // 2)
            vertical.setValue(vertical.value() + top.y())
        finally:
            self._placing = False
        self._set_page_index(index)
        self._schedule_render()

    @property
    def edit_mode(self) -> bool:
        """Return whether hovering shows text and graphic outlines."""
        return self._edit_mode

    def set_edit_mode(self, active: bool) -> None:
        """Toggle the editor's hover affordance while retaining reader double-clicks."""
        if self._edit_mode == active:
            return
        self._edit_mode = active
        if not active:
            self._clear_edit_outline()
        self.edit_mode_changed.emit(active)

    def page_item(self, page_index: int) -> QGraphicsRectItem:
        """Return the scene parent whose local position is in display-page points."""
        if not 0 <= page_index < len(self._pages):
            raise IndexError(page_index)
        return self._pages[page_index]

    def page_raster_scale(self, page_index: int) -> float:
        """Return the bounded raster scale currently used for a page."""
        if self._document is None:
            raise ValueError("no open document")
        self.page_item(page_index)
        return self._render_key(self._document, page_index)[1]

    def prioritize_editor_frame(self) -> None:
        """Paint the new editor before rendering any queued neighboring pages."""
        if self.isVisible():
            self._editor_frame_pending = True
            self._render_timer.stop()
            self.viewport().update()

    def refresh_page(self, page_index: int) -> None:
        """Refresh a content change without moving the viewport or rebuilding the scene."""
        self.page_item(page_index)
        self._clear_edit_outline()
        self._hover_objects = None
        self._schedule_render()

    def page_point_at(self, viewport_point: QPointF) -> tuple[int, QPointF] | None:
        """Map a viewport point to a page number and unscaled display-page position."""
        if not self._pages:
            return None
        inverse, invertible = self.viewportTransform().inverted()
        if not invertible:
            return None
        point = inverse.map(viewport_point)
        index = bisect_right(self._tops, point.y()) - 1
        if not 0 <= index < len(self._pages):
            return None
        page = self._pages[index]
        local = page.mapFromScene(point)
        return (index, local) if page.rect().contains(local) else None

    def set_graphic_hint_provider(self, provider: _GraphicHint) -> None:
        """Use verified object geometry and editability to display graphic hover hints."""
        self._graphic_hint_provider = provider
        self.refresh_graphic_hint()

    def refresh_graphic_hint(self) -> None:
        """Remove the previous hover outline while selection or mode changes."""
        self._clear_edit_outline()

    def _clear_edit_outline(self) -> None:
        if self._edit_outline is not None:
            self.scene().removeItem(self._edit_outline)
            self._edit_outline = None

    def _grabbed_editor_at(self, point: QPointF) -> bool:
        focus = self.scene().focusItem()
        if (
            focus is None
            or not focus.flags() & QGraphicsItem.GraphicsItemFlag.ItemAcceptsInputMethod
        ):
            return False
        inverse, invertible = self.viewportTransform().inverted()
        return invertible and focus.contains(focus.mapFromScene(inverse.map(point)))

    def text_at(self, index: int, point: QPointF) -> TextBlock | None:
        """Return the text block under a point in display-page coordinates."""
        document = self._document
        if document is None or document.is_closed:
            return None
        try:
            return block_at(document, index, (point.x(), point.y()))
        except (RuntimeError, ValueError):
            logger.debug("无法提取第 %s 页的文字区域", index + 1, exc_info=True)
            return None

    def _object_at(self, index: int, point: QPointF) -> Rect | None:
        document = self._document
        if document is None or document.is_closed:
            return None
        revision = document.revision(index)
        if self._hover_objects is None or self._hover_objects[:2] != (index, revision):
            try:
                self._hover_objects = (index, revision, document.visual_object_bounds(index))
            except (RuntimeError, ValueError):
                logger.debug("无法提取第 %s 页的对象区域", index + 1, exc_info=True)
                return None
        matches = (
            box
            for box in self._hover_objects[2]
            if box[0] <= point.x() <= box[2] and box[1] <= point.y() <= box[3]
        )
        return min(matches, key=lambda box: (box[2] - box[0]) * (box[3] - box[1]), default=None)

    def _outline_at(self, point: QPointF) -> None:
        hit = self.page_point_at(point)
        if hit is None or self._grabbed_editor_at(point):
            self._clear_edit_outline()
            return
        index, local = hit
        text = self.text_at(index, local)
        if text is not None:
            bounds, reason = text.bbox, text.reason
        elif self._graphic_hint_provider is not None:
            bounds, reason = self._graphic_hint_provider(index, local)
        else:
            bounds, reason = self._object_at(index, local), None
        if bounds is None:
            self._clear_edit_outline()
            return
        parent = self._pages[index]
        if self._edit_outline is None or self._edit_outline.parentItem() is not parent:
            self._clear_edit_outline()
            self._edit_outline = QGraphicsRectItem(parent)
            self._edit_outline.setZValue(3)
            self._edit_outline.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        x0, y0, x1, y1 = bounds
        self._edit_outline.setRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        color = QColor("#1768ac" if reason is None else "#696f78")
        pen = QPen(color, 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._edit_outline.setPen(pen)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._edit_mode and not event.buttons():
            self._outline_at(event.position())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._clear_edit_outline()
        super().leaveEvent(event)

    def viewportEvent(self, event: QEvent) -> bool:
        if (
            isinstance(event, QHelpEvent)
            and event.type() == QEvent.Type.ToolTip
            and self._edit_mode
        ):
            document = self._document
            hit = self.page_point_at(QPointF(event.pos()))
            if document is not None and not document.is_closed and hit is not None:
                page, point = hit
                block = self.text_at(page, point)
                try:
                    if block is not None:
                        reason = block.reason
                    elif self._graphic_hint_provider is not None:
                        bounds, reason = self._graphic_hint_provider(page, point)
                        if bounds is None and reason is None:
                            reason = page_edit_reason(document, page)
                    else:
                        reason = page_edit_reason(document, page)
                except (RuntimeError, ValueError):
                    logger.debug("无法读取页面编辑限制", exc_info=True)
                    reason = None
                if reason:
                    QToolTip.showText(event.globalPos(), reason, self.viewport())
                    return True
            QToolTip.hideText()
        return super().viewportEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        hit = self.page_point_at(point)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and hit
            and not self._grabbed_editor_at(point)
        ):
            index, local = hit
            block = self.text_at(index, local)
            if block is not None:
                if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                    lines = (
                        (abs(line.baseline - local.y()), line.bbox[2] - line.bbox[0], i)
                        for i, line in enumerate(block.lines)
                        if line.bbox[0] <= local.x() <= line.bbox[2]
                        and line.bbox[1] <= local.y() <= line.bbox[3]
                    )
                    selected = min(lines, default=None)
                    if selected is not None:
                        number = selected[-1]
                        block = select_lines(block, number, number + 1)
                self._clear_edit_outline()
                self.text_edit_requested.emit(block, local)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def set_search_page_matches(self, page_index: int, matches: list[Rect]) -> None:
        """Update one page's highlights in its display coordinate space."""
        if not 0 <= page_index < len(self._pages) or not matches:
            return
        self._search_matches[page_index] = matches
        self._remove_search_overlay(page_index)
        self._schedule_render()

    def clear_search_matches(self) -> None:
        """Clear both the regular highlights and the active search result."""
        for page_index in tuple(self._search_overlays):
            self._remove_search_overlay(page_index)
        self._search_matches.clear()
        self._active_match = None

    def reveal_search_match(self, page_index: int, rect: Rect) -> None:
        """Focus the match itself, even when it lies far from the top of its page."""
        if not 0 <= page_index < len(self._pages):
            return
        if self._active_match is not None:
            self._remove_search_overlay(self._active_match[0])
        self._active_match = (page_index, rect)
        self._remove_search_overlay(page_index)
        page = self._pages[page_index]
        left, top, right, bottom = rect
        self._placing = True
        try:
            self.centerOn(page.mapToScene(QPointF((left + right) / 2, (top + bottom) / 2)))
        finally:
            self._placing = False
        self._set_page_index(page_index)
        self._schedule_render()

    def _remove_search_overlay(self, page_index: int) -> None:
        for overlay in self._search_overlays.pop(page_index, ()):
            self.scene().removeItem(overlay)

    def _sync_search_overlays(self, window: range) -> None:
        for index in tuple(self._search_overlays):
            if index not in window:
                self._remove_search_overlay(index)
        for index in window:
            if index in self._search_overlays or index not in self._search_matches:
                continue
            regular = QPainterPath()
            regular.setFillRule(Qt.FillRule.WindingFill)
            active = QPainterPath()
            for xmin, ymin, xmax, ymax in self._search_matches[index]:
                bounds = (xmin, ymin, xmax, ymax)
                path = active if self._active_match == (index, bounds) else regular
                path.addRect(QRectF(xmin, ymin, xmax - xmin, ymax - ymin))
            overlays = []
            for path, color, z in (
                (regular, QColor(255, 213, 68, 100), 1),
                (active, QColor(255, 140, 32, 153), 2),
            ):
                if path.isEmpty():
                    continue
                item = QGraphicsPathItem(path, self._pages[index])
                item.setBrush(color)
                item.setPen(QPen(Qt.PenStyle.NoPen))
                item.setZValue(z)
                item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                overlays.append(item)
            self._search_overlays[index] = overlays

    def set_zoom(self, zoom: float) -> None:
        """Set document zoom within the supported 10% to 800% range."""
        self._zoom_at(zoom, self.viewport().rect().center())

    def fit_width(self) -> None:
        """Fit the active page to the viewport width."""
        self._fit(False)

    def fit_page(self) -> None:
        """Fit the entire active page inside the viewport."""
        self._fit(True)

    def _fit(self, entire_page: bool) -> None:
        index = self._page_index
        if index < 0:
            return
        rect = self._pages[index].rect()
        dpi_scale = display_scale(1.0, self.logicalDpiX())
        width = self.viewport().width() / (rect.width() + 2 * _MARGIN)
        height = self.viewport().height() / (rect.height() + 2 * _MARGIN)
        zoom = (min(width, height) if entire_page else width) / dpi_scale
        self._zoom_at(zoom, self.viewport().rect().center(), keep_page=True)
        self.goto_page(index)

    def _set_transform(self) -> None:
        scale = display_scale(self._zoom, self.logicalDpiX())
        self.setTransform(QTransform.fromScale(scale, scale))

    def _zoom_at(self, zoom: float, anchor: QPoint, *, keep_page: bool = False) -> None:
        if not isfinite(zoom):
            return
        zoom = min(max(zoom, _MIN_ZOOM), _MAX_ZOOM)
        if zoom == self._zoom and self.transform().m11() == display_scale(zoom, self.logicalDpiX()):
            return
        point = self.mapToScene(anchor)
        changed = zoom != self._zoom
        self._placing = True
        try:
            self._zoom = zoom
            self._set_transform()
            offset = self.mapFromScene(point) - anchor
            horizontal = self.horizontalScrollBar()
            vertical = self.verticalScrollBar()
            horizontal.setValue(horizontal.value() + offset.x())
            vertical.setValue(vertical.value() + offset.y())
        finally:
            self._placing = False
        first, stop = self._visible_pages()
        if self._pages and not keep_page and not first <= self._page_index < stop:
            self._sync_center_page()
        if changed:
            self.zoom_changed.emit(zoom)
        self._schedule_render()

    def _set_page_index(self, index: int) -> None:
        if index != self._page_index:
            self._page_index = index
            self.page_changed.emit(index)

    def _visible_pages(self) -> tuple[int, int]:
        viewport = self.mapToScene(self.viewport().rect()).boundingRect()
        return bisect_right(self._bottoms, viewport.top()), bisect_left(
            self._tops, viewport.bottom()
        )

    def _sync_center_page(self) -> None:
        center = self.mapToScene(self.viewport().rect().center()).y()
        self._set_page_index(min(bisect_right(self._bottoms, center), len(self._pages) - 1))

    def _schedule_render(self) -> None:
        if self._pages and not self._editor_frame_pending and not self._render_timer.isActive():
            self._render_timer.start(0)

    def _render_key(self, document: PdfDocument, index: int) -> _RenderKey:
        width = max(self._pages[index].rect().width(), 1.0)
        height = max(self._pages[index].rect().height(), 1.0)
        scale = display_scale(self._zoom, self.logicalDpiX(), self.devicePixelRatioF())
        scale *= _RENDER_QUALITY_SCALE[self._render_quality]
        # Leave a one-pixel rounding margin at the page edge in the renderer.
        scale = min(
            scale,
            (_MAX_RASTER_SIDE - 1) / max(width, height),
            sqrt((_MAX_RASTER_PIXELS - 2 * _MAX_RASTER_SIDE) / (width * height)),
        )
        return index, scale, document.revision(index)

    def _render_visible(self) -> None:
        document = self._document
        if document is None or document.is_closed or not self.isVisible():
            return
        first, stop = self._visible_pages()
        window = range(max(first - 1, 0), min(stop + 1, len(self._pages)))
        self._sync_search_overlays(window)
        keys = {index: self._render_key(document, index) for index in window}
        for index, (key, item) in list(self._displayed.items()):
            if keys.get(index) != key:
                self.scene().removeItem(item)
                del self._displayed[index]

        # Restore cached pages first, then render one miss per turn of the event loop.
        misses: list[_RenderKey] = []
        for index, key in keys.items():
            if index in self._displayed or self._failed.get(index) == key:
                continue
            pixmap = self._cache.get(key)
            if pixmap is None:
                misses.append(key)
            else:
                self._cache.move_to_end(key)
                self._show_pixmap(key, pixmap)
        if not misses:
            return
        key = min(
            misses,
            key=lambda candidate: (
                not first <= candidate[0] < stop,
                abs(candidate[0] - self._page_index),
            ),
        )
        index, scale, _ = key
        try:
            raster = document.render(index, scale)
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
        except (RuntimeError, ValueError, MemoryError):
            self._failed[index] = key
            logger.exception("PDF 页面 %s 渲染失败", index + 1)
            self.render_failed.emit(index, self.tr("页面渲染失败"))
        else:
            self._failed.pop(index, None)
            self._remember(key, pixmap)
            self._show_pixmap(key, pixmap)
        if len(misses) > 1:
            self._schedule_render()

    def _show_pixmap(self, key: _RenderKey, pixmap: QPixmap) -> None:
        page = self._pages[key[0]]
        item = QGraphicsPixmapItem(pixmap, page)
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        rect = page.rect()
        item.setTransform(
            QTransform.fromScale(rect.width() / pixmap.width(), rect.height() / pixmap.height())
        )
        self._displayed[key[0]] = key, item

    def _remember(self, key: _RenderKey, pixmap: QPixmap) -> None:
        self._cache[key] = pixmap
        self._cached_bytes += pixmap.width() * pixmap.height() * 4
        while self._cached_bytes > _CACHE_BYTES:
            _, oldest = self._cache.popitem(last=False)
            self._cached_bytes -= oldest.width() * oldest.height() * 4

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        if self._pages and not self._placing:
            if dy:
                self._sync_center_page()
            self._schedule_render()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._zoom_at(self._zoom, self.viewport().rect().center())
        self._schedule_render()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._editor_frame_pending:
            self._editor_frame_pending = False
            self._schedule_render()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._schedule_render()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._zoom_at(self._zoom, self.viewport().rect().center())
            self._schedule_render()
        elif event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self._update_background_brush()
        return result

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y() or event.pixelDelta().y()
            steps = min(max(delta / 120.0, -20.0), 20.0)
            self._zoom_at(self._zoom * _ZOOM_STEP**steps, event.position().toPoint())
            event.accept()
        else:
            super().wheelEvent(event)

    def inputMethodQuery(self, query: Qt.InputMethodQuery) -> object:
        focus = self.scene().focusItem() if self.scene() is not None else None
        if (
            focus is None
            or not focus.flags() & QGraphicsItem.GraphicsItemFlag.ItemAcceptsInputMethod
        ):
            return super().inputMethodQuery(query)
        if query == Qt.InputMethodQuery.ImEnabled:
            return True
        value = focus.inputMethodQuery(query)
        if isinstance(value, QRectF) and query in (
            Qt.InputMethodQuery.ImCursorRectangle,
            Qt.InputMethodQuery.ImAnchorRectangle,
            Qt.InputMethodQuery.ImInputItemClipRectangle,
        ):
            mapped = self.viewportTransform().mapRect(focus.mapRectToScene(value))
            mapped.translate(self.viewport().pos())
            return mapped
        return super().inputMethodQuery(query) if value is None else value

    def keyPressEvent(self, event: QKeyEvent) -> None:
        focus = self.scene().focusItem()
        if (
            focus is not None
            and focus.flags() & QGraphicsItem.GraphicsItemFlag.ItemAcceptsInputMethod
        ):
            super().keyPressEvent(event)
            return
        keys = {
            Qt.Key.Key_PageUp: self._page_index - 1,
            Qt.Key.Key_PageDown: self._page_index + 1,
            Qt.Key.Key_Home: 0,
            Qt.Key.Key_End: len(self._pages) - 1,
        }
        if event.key() in keys and self._pages:
            self.goto_page(keys[event.key()])
            event.accept()
        else:
            super().keyPressEvent(event)
