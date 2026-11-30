"""Exercise thumbnail multi-selection and the Qt drag reorder boundary."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pymupdf
import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragMoveEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.panels import thumbnails
from frpdf.ui.panels.thumbnails import ThumbnailPanel


def _document(pages: int) -> PdfDocument:
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page()
        return PdfDocument.from_bytes(pdf.tobytes())


@contextmanager
def _loaded(panel: ThumbnailPanel, pages: int) -> Iterator[None]:
    with _document(pages) as document:
        panel.set_document(document)
        try:
            yield
        finally:
            panel.set_document(None)


class _Drop(QDropEvent):
    def __init__(self, point: QPoint, mime: QMimeData, source: QWidget) -> None:
        super().__init__(
            QPointF(point),
            Qt.DropAction.MoveAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self._source = source

    def source(self) -> QWidget:
        return self._source


class _Move(QDragMoveEvent):
    def __init__(self, point: QPoint, mime: QMimeData, source: QWidget) -> None:
        super().__init__(
            QPointF(point),
            Qt.DropAction.MoveAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self._source = source

    def source(self) -> QWidget:
        return self._source


def test_multi_selection_drag_reports_original_gap(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = ThumbnailPanel()
    qtbot.addWidget(panel)
    panel.resize(185, 860)
    panel.show()
    with _loaded(panel, 5):
        panel.set_reorder_enabled(True)
        model = panel.model()
        viewport = panel.viewport()
        first = panel.visualRect(model.index(0, 0)).center()
        qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=first)
        qtbot.mouseClick(
            viewport,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
            pos=panel.visualRect(model.index(2, 0)).center(),
        )
        panel.set_current_page(2)
        assert panel.selected_pages() == (0, 2)

        class Drag:
            def __init__(self, source: ThumbnailPanel) -> None:
                assert source is panel

            def setMimeData(self, mime: QMimeData) -> None:
                self.mime = mime

            def exec(self, actions: Qt.DropAction) -> None:
                assert actions == Qt.DropAction.MoveAction
                target = panel.visualRect(model.index(3, 0)).bottomLeft() + QPoint(5, -1)
                foreign = _Drop(target, self.mime, QWidget())
                panel.dropEvent(foreign)
                assert not foreign.isAccepted()
                move = _Move(target, self.mime, panel)
                panel.dragMoveEvent(move)
                assert move.isAccepted()
                drop = _Drop(target, self.mime, panel)
                panel.dropEvent(drop)
                assert drop.isAccepted()

        monkeypatch.setattr(thumbnails, "QDrag", Drag)
        with qtbot.waitSignal(panel.order_requested) as emitted:
            qtbot.mousePress(viewport, Qt.MouseButton.LeftButton, pos=first)
            moved = first + QPoint(0, 35)
            event = QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(moved),
                QPointF(viewport.mapToGlobal(moved)),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(viewport, event)
            qtbot.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=moved)
        assert emitted.args == [(0, 2), 4]


def test_drag_scrolls_and_pending_drop_is_invalidated_by_document_replacement(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = ThumbnailPanel()
    qtbot.addWidget(panel)
    panel.resize(170, 480)
    panel.show()
    with _document(2) as second, _loaded(panel, 18):
        panel.set_current_page(0)
        panel.set_reorder_enabled(True)

        class Drag:
            def __init__(self, source: ThumbnailPanel) -> None:
                assert source is panel

            def setMimeData(self, mime: QMimeData) -> None:
                self.mime = mime

            def exec(self, actions: Qt.DropAction) -> None:
                bottom = panel.viewport().rect().bottomLeft() + QPoint(10, -1)
                move = _Move(bottom, self.mime, panel)
                panel.dragMoveEvent(move)
                assert move.isAccepted()
                qtbot.waitUntil(lambda: panel.verticalScrollBar().value() > 0)
                panel.set_document(second)
                stale = _Drop(bottom, self.mime, panel)
                panel.dropEvent(stale)
                assert not stale.isAccepted()

        monkeypatch.setattr(thumbnails, "QDrag", Drag)
        with qtbot.assertNotEmitted(panel.order_requested):
            panel.startDrag(panel.model().supportedDragActions())

        panel.set_reorder_enabled(False)
        assert not panel.dragEnabled() and not panel.viewport().acceptDrops()
