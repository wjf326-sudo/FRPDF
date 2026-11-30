"""Exercise thumbnail batching and navigation in the Qt event loop."""

from __future__ import annotations

import pymupdf
import pytest
from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QDockWidget
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument, Rect, RenderedImage
from frpdf.ui.main_window import MainWindow
from frpdf.ui.panels.thumbnails import ThumbnailModel, ThumbnailPanel


def _document(page_count: int, *, first_rotation: int = 0) -> PdfDocument:
    with pymupdf.open() as pdf:
        for row in range(page_count):
            page = pdf.new_page(width=400, height=600)
            page.draw_rect(pymupdf.Rect(70, 70, 250, 170), fill=(0, 0, 1))
            if row == 0:
                page.set_rotation(first_rotation)
        return PdfDocument.from_bytes(pdf.tobytes())


def _icon(panel: ThumbnailPanel, row: int) -> QIcon | None:
    model = panel.model()
    icon = model.data(model.index(row, 0), Qt.ItemDataRole.DecorationRole)
    return icon if isinstance(icon, QIcon) and not icon.isNull() else None


def test_batches_render_only_visible_pages_on_qt_thread(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = ThumbnailPanel()
    panel.resize(170, 460)
    qtbot.addWidget(panel)
    panel.show()
    with _document(150, first_rotation=90) as document:
        rendered: list[int] = []
        render = document.render

        def track_render(row: int, scale: float, clip: Rect | None = None) -> RenderedImage:
            assert QThread.currentThread() == panel.thread()
            rendered.append(row)
            return render(row, scale, clip)

        monkeypatch.setattr(document, "render", track_render)
        panel.set_document(document)
        panel.set_current_page(0)
        assert panel.model().rowCount() == 150
        assert not rendered
        qtbot.waitUntil(lambda: _icon(panel, 0) is not None)
        icon = _icon(panel, 0)
        assert icon is not None
        assert all(size.width() > size.height() for size in icon.availableSizes())
        assert len(rendered) < 10
        assert _icon(panel, 149) is None

        panel.verticalScrollBar().setValue(panel.verticalScrollBar().maximum())
        qtbot.waitUntil(lambda: _icon(panel, 149) is not None)
        assert len(rendered) < 15
        panel.set_document(None)


def test_thumbnail_navigation_syncs_both_directions(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    panel = window.findChild(ThumbnailPanel, "thumbnailList")
    dock = window.findChild(QDockWidget, "thumbnailDock")
    assert panel is not None and dock is not None
    assert dock.isHidden()
    window.set_document(_document(40))
    assert dock.isVisible()

    with qtbot.assertNotEmitted(panel.page_requested):
        window.view.goto_page(25)
        assert panel.currentIndex().row() == 25

    target = panel.model().index(24, 0)
    panel.scrollTo(target)
    qtbot.mouseClick(
        panel.viewport(), Qt.MouseButton.LeftButton, pos=panel.visualRect(target).center()
    )
    assert window.view.page_index == 24
    qtbot.keyClick(panel, Qt.Key.Key_Down)
    assert window.view.page_index == 25

    window.set_document(None)
    assert dock.isHidden()
    assert not panel.currentIndex().isValid()
    assert panel.model().rowCount() == 0


def test_document_replacement_clears_old_thumbnail_and_closes_document(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    panel = window.findChild(ThumbnailPanel, "thumbnailList")
    assert panel is not None
    original = _document(50, first_rotation=90)
    replacement = _document(2)
    window.set_document(original)
    qtbot.waitUntil(lambda: _icon(panel, 0) is not None)
    window.set_document(replacement)
    assert original.is_closed
    assert panel.model().rowCount() == 2
    assert panel.currentIndex().row() == 0
    assert _icon(panel, 0) is None
    qtbot.waitUntil(lambda: _icon(panel, 0) is not None)
    icon = _icon(panel, 0)
    assert icon is not None
    assert all(size.width() < size.height() for size in icon.availableSizes())
    window.close()
    assert replacement.is_closed


def test_thumbnail_cache_evicts_old_rows(qtbot: QtBot) -> None:
    panel = ThumbnailPanel()
    qtbot.addWidget(panel)
    model = panel.model()
    assert isinstance(model, ThumbnailModel)
    with _document(85) as document:
        panel.set_document(document)
        for row in range(document.page_count):
            assert not model.render_batch([row], 1)
        assert _icon(panel, 84) is not None
        assert _icon(panel, 0) is None
        assert not model.render_batch([0], 1)
        assert _icon(panel, 0) is not None
        panel.set_document(None)
