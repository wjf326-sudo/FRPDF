"""Reader tests that exercise the real Qt event loop and PDF document."""

from __future__ import annotations

from math import ceil

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsPixmapItem
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument, Rect, RenderedImage
from frpdf.core.geometry import display_scale
from frpdf.ui.viewer import page_view
from frpdf.ui.viewer.page_view import PageView


def _document(count: int, width: float = 240, height: float = 360) -> PdfDocument:
    with pymupdf.open() as source:
        for i in range(count):
            page = source.new_page(width=width, height=height)
            page.insert_text((16, 30), str(i + 1), fontname="helv")
        return PdfDocument.from_bytes(source.tobytes())


def _view(qtbot: QtBot, document: PdfDocument) -> PageView:
    result = PageView()
    qtbot.addWidget(result)
    result.resize(360, 230)
    result.show()
    result.set_document(document)
    return result


def _track_render(monkeypatch: pytest.MonkeyPatch, document: PdfDocument) -> list[int]:
    rendered: list[int] = []
    render = document.render

    def track(index: int, scale: float, clip: Rect | None = None) -> RenderedImage:
        rendered.append(index)
        return render(index, scale, clip)

    monkeypatch.setattr(document, "render", track)
    return rendered


def test_500_page_view_builds_placeholders_and_renders_on_demand(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _document(500) as document:
        rendered = _track_render(monkeypatch, document)
        view = _view(qtbot, document)
        assert view.document is document and view.page_index == 0
        assert len(view.scene().items()) == 500
        assert not rendered
        qtbot.waitUntil(lambda: set(view._displayed) == {0, 1})
        assert rendered == [0, 1]

        view.goto_page(350)
        qtbot.waitUntil(lambda: set(view._displayed) == {349, 350, 351})
        assert rendered[2:] == [350, 349, 351]
        assert view.page_index == 350
        assert sum(isinstance(item, QGraphicsPixmapItem) for item in view.scene().items()) == 3
        view.set_document(None)
        assert view.page_index == -1 and view.document is None
        assert not view.scene().items()


def test_navigation_keys_clamp_and_emit_only_changes(qtbot: QtBot) -> None:
    with _document(4) as document:
        view = PageView()
        qtbot.addWidget(view)
        view.resize(360, 230)
        view.show()
        changes: list[int] = []
        view.page_changed.connect(changes.append)
        view.set_document(document)
        view.goto_page(-12)
        qtbot.keyClick(view, Qt.Key.Key_PageDown)
        assert view.page_index == 1
        qtbot.keyClick(view, Qt.Key.Key_End)
        view.goto_page(99)
        assert view.page_index == 3
        qtbot.keyClick(view, Qt.Key.Key_PageUp)
        qtbot.keyClick(view, Qt.Key.Key_Home)
        view.set_document(None)
        assert changes == [0, 1, 3, 2, 0, -1]


def test_cache_reuses_recent_pages_and_evicts_older_rasters(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _document(8) as document:
        rendered = _track_render(monkeypatch, document)
        view = _view(qtbot, document)
        qtbot.waitUntil(lambda: set(view._displayed) == {0, 1})
        capacity = view._cached_bytes * 2
        monkeypatch.setattr(page_view, "_CACHE_BYTES", capacity)

        view.goto_page(2)
        qtbot.waitUntil(lambda: set(view._displayed) == {1, 2, 3})
        assert rendered.count(1) == 1
        view.goto_page(0)
        qtbot.waitUntil(lambda: set(view._displayed) == {0, 1})
        assert rendered.count(0) == 1

        view.goto_page(5)
        qtbot.waitUntil(lambda: set(view._displayed) == {4, 5, 6})
        assert view._cached_bytes <= capacity
        assert len(view._cache) == 4
        view.goto_page(0)
        qtbot.waitUntil(lambda: set(view._displayed) == {0, 1})
        assert rendered.count(0) == 1
        assert rendered.count(1) == 2
        assert view._cached_bytes <= capacity


def test_zoom_limits_ctrl_wheel_fit_and_dpi_raster(qtbot: QtBot) -> None:
    with _document(3) as document:
        view = _view(qtbot, document)
        zooms: list[float] = []
        view.zoom_changed.connect(zooms.append)
        view.set_zoom(12.0)
        view.set_zoom(8.0)
        view.set_zoom(float("nan"))
        view.set_zoom(0.02)
        assert zooms == [8.0, 0.1]

        view.set_zoom(2.0)
        view.goto_page(1)
        qtbot.waitUntil(lambda: 1 in view._displayed)
        scale = display_scale(2, view.logicalDpiX(), view.devicePixelRatioF())
        assert view._displayed[1][1].pixmap().width() == ceil(240 * scale - 0.001)
        assert view.transform().m11() == pytest.approx(display_scale(2, view.logicalDpiX()))

        center = view.viewport().rect().center()
        wheel = QWheelEvent(
            QPointF(center),
            QPointF(view.viewport().mapToGlobal(center)),
            QPoint(),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(view.viewport(), wheel)
        assert view.zoom == pytest.approx(2.4)

        view.fit_width()
        assert view.page_index == 1
        width_zoom = view.zoom
        view.fit_page()
        assert view.page_index == 1
        assert view.zoom < width_zoom
        page = view.mapFromScene(view._pages[1].sceneBoundingRect()).boundingRect()
        assert view.viewport().rect().contains(page)
        view.set_document(None)


def test_anchor_zoom_updates_a_page_index_that_leaves_the_viewport(qtbot: QtBot) -> None:
    with _document(30) as document:
        view = _view(qtbot, document)
        view.set_zoom(0.1)
        view.goto_page(0)
        assert view.page_index == 0
        view.set_zoom(2.0)
        first, stop = view._visible_pages()
        assert first > 0
        assert first <= view.page_index < stop
        view.goto_page(0)
        assert view.page_index == 0
        view.set_document(None)


def test_huge_page_raster_is_bounded_before_rendering(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    width, height = 5000, 7000
    with _document(1, width, height) as document:
        sizes: list[tuple[int, int]] = []

        def raster_size(index: int, scale: float, clip: Rect | None = None) -> RenderedImage:
            assert index == 0 and clip is None
            sizes.append((ceil(width * scale), ceil(height * scale)))
            return RenderedImage(1, 1, 3, b"\xff\xff\xff")

        monkeypatch.setattr(document, "render", raster_size)
        view = _view(qtbot, document)
        view.set_zoom(8)
        qtbot.waitUntil(lambda: 0 in view._displayed)
        assert len(sizes) == 1
        rw, rh = sizes[0]
        assert rw * rh <= page_view._MAX_RASTER_PIXELS
        assert max(rw, rh) <= page_view._MAX_RASTER_SIDE
        view.set_document(None)
