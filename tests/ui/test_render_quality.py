"""Exercise screen raster quality without disturbing the PDF coordinate space."""

from math import ceil

import pymupdf
import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QInputMethodEvent, QPalette, QTextCursor
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument, Rect, RenderedImage
from frpdf.core.geometry import display_scale
from frpdf.core.text_model import extract_blocks
from frpdf.ui.editor.controller import TextEditingController
from frpdf.ui.viewer import page_view
from frpdf.ui.viewer.page_view import PageView


def _document(width: float = 240, height: float = 220) -> PdfDocument:
    with pymupdf.open() as source:
        page = source.new_page(width=width, height=height)
        page.draw_rect((20, 30, 190, 90), fill=(0.75, 0.84, 0.95), color=None)
        page.insert_text((35, 65), "Editable sample", fontsize=14)
        return PdfDocument.from_bytes(source.tobytes())


def _view(qtbot: QtBot, document: PdfDocument) -> PageView:
    view = PageView()
    view.resize(450, 360)
    qtbot.addWidget(view, before_close_func=lambda widget: widget.set_document(None))
    view.show()
    view.set_document(document)
    return view


def _wait_for_raster(qtbot: QtBot, view: PageView, scale: float) -> None:
    qtbot.waitUntil(
        lambda: 0 in view._displayed and view._displayed[0][0][1] == pytest.approx(scale)
    )


@pytest.mark.visual
def test_quality_changes_actual_pixel_density_and_keeps_scene_cache_and_pdf(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _document() as document:
        calls: list[float] = []
        render = document.render

        def track(page: int, scale: float, clip: Rect | None = None) -> RenderedImage:
            calls.append(scale)
            return render(page, scale, clip)

        monkeypatch.setattr(document, "render", track)
        view = _view(qtbot, document)
        base = display_scale(view.zoom, view.logicalDpiX(), view.devicePixelRatioF())
        _wait_for_raster(qtbot, view, base)
        assert view.render_quality == "balanced"
        page = view.page_item(0)
        transform = view.viewportTransform()
        point = QPointF(view.mapFromScene(page.mapToScene(QPointF(60, 50))))
        hit = view.page_point_at(point)
        raster_bounds = view._displayed[0][1].mapRectToParent(view._displayed[0][1].boundingRect())
        assert raster_bounds == page.rect()
        original = render(0, 2.0)
        view.set_search_page_matches(0, [(25, 40, 85, 55)])
        qtbot.waitUntil(lambda: bool(view._search_overlays.get(0)))
        highlight = view._search_overlays[0][0]
        reset: list[bool] = []
        view.scene_resetting.connect(lambda: reset.append(True))

        for quality, factor in (("performance", 0.75), ("high", 1.5), ("balanced", 1.0)):
            view.set_render_quality(quality)
            assert view.render_quality == quality
            _wait_for_raster(qtbot, view, base * factor)
            raster = view._displayed[0][1]
            assert raster.pixmap().width() == ceil(240 * base * factor - 0.001)
            assert raster.mapRectToParent(raster.boundingRect()) == raster_bounds
            assert view.viewportTransform() == transform and view.page_point_at(point) == hit
            assert view.page_item(0) is page and view._search_overlays[0][0] is highlight

        with pytest.raises(ValueError, match="渲染质量"):
            view.set_render_quality("invalid")
        assert view.render_quality == "balanced" and view.page_index == 0
        assert calls == pytest.approx([base, 0.75 * base, 1.5 * base])
        assert view._cached_bytes <= page_view._CACHE_BYTES
        assert not reset and document.revision(0) == 0 and not document.can_undo
        assert render(0, 2.0) == original
        view.set_document(None)


def test_high_quality_respects_limits_and_reuses_identical_capped_raster(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _document(5_000, 7_000) as document:
        requested: list[float] = []

        def bounded(page: int, scale: float, clip: Rect | None = None) -> RenderedImage:
            assert page == 0 and clip is None
            requested.append(scale)
            return RenderedImage(1, 1, 3, b"\xff\xff\xff")

        monkeypatch.setattr(document, "render", bounded)
        view = _view(qtbot, document)
        monkeypatch.setattr(view, "devicePixelRatioF", lambda: 2.0)
        view.set_zoom(8.0)
        view.set_render_quality("high")
        scale = view.page_raster_scale(0)
        _wait_for_raster(qtbot, view, scale)
        width, height = ceil(5_000 * scale), ceil(7_000 * scale)
        assert width * height <= page_view._MAX_RASTER_PIXELS
        assert max(width, height) <= page_view._MAX_RASTER_SIDE
        item = view._displayed[0][1]
        view.set_render_quality("balanced")
        assert view.page_raster_scale(0) == scale
        view._render_visible()
        assert view._displayed[0][1] is item and requested == [scale]
        view.set_document(None)


@pytest.mark.visual
def test_quality_change_preserves_an_active_text_draft_and_ime_preedit(qtbot: QtBot) -> None:
    with _document() as document:
        view = _view(qtbot, document)
        view.activateWindow()
        qtbot.waitUntil(view.isActiveWindow)
        controller = TextEditingController(view)
        (block,) = extract_blocks(document, 0)
        original = document.render(0, 2.0)
        controller.open_block(block, QPointF(45, 60))
        editor = controller.editor
        background = controller._background
        assert editor is not None and background is not None
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        editor.setTextCursor(cursor)
        QApplication.sendEvent(view, QInputMethodEvent("ceshi", []))
        assert editor.composing
        draft_position = editor.mapRectToParent(editor.boundingRect())
        background_bounds = background.mapRectToParent(background.boundingRect())
        assert background_bounds == QRectF(0.0, 0.0, 240.0, 220.0)

        view.set_render_quality("high")
        _wait_for_raster(qtbot, view, view.page_raster_scale(0))
        assert controller.editor is editor and controller._background is background
        assert view.scene().focusItem() is editor and editor.composing
        assert editor.mapRectToParent(editor.boundingRect()) == draft_position
        assert background.mapRectToParent(background.boundingRect()) == background_bounds
        commit = QInputMethodEvent()
        commit.setCommitString("测试")
        QApplication.sendEvent(view, commit)
        assert not editor.composing and editor.toPlainText() == "Editable sample测试"
        assert document.render(0, 2.0) == original and not document.can_undo
        controller.cancel()
        view.set_document(None)


@pytest.mark.visual
def test_theme_changes_the_area_around_pages_and_survives_quality_changes(qtbot: QtBot) -> None:
    with _document() as document:
        view = _view(qtbot, document)
        page = view.page_item(0)
        bounds = page.sceneBoundingRect()
        original = document.render(0, 2.0)
        light = QPalette(view.palette())
        light.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        dark = QPalette(light)
        dark.setColor(QPalette.ColorRole.Window, QColor("#202631"))
        dark.setColor(QPalette.ColorRole.Dark, QColor("#141923"))

        view.setPalette(light)
        assert view.backgroundBrush().color() == QColor("#e5e9ef")
        view.setPalette(dark)
        assert view.backgroundBrush().color() == QColor("#141923")
        view.set_render_quality("performance")
        _wait_for_raster(qtbot, view, view.page_raster_scale(0))
        assert view.backgroundBrush().color() == QColor("#141923")
        assert view.page_item(0) is page and page.sceneBoundingRect() == bounds
        assert page.brush().color() == QColor("#ffffff")
        assert document.render(0, 2.0) == original

        view.setPalette(light)
        assert view.backgroundBrush().color() == QColor("#e5e9ef")
        assert document.revision(0) == 0 and not document.can_undo
        view.set_document(None)
