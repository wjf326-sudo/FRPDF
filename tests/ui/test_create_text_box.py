"""Exercise new text boxes through the main window and real viewer input."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QAction, QInputMethodEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.text_model import extract_blocks
from frpdf.ui.main_window import MainWindow


def _document(
    *, crop: bool = False, rotated: bool = False, read_only: bool = False, neighbor: bool = False
) -> PdfDocument:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=480, height=360)
        if neighbor:
            page.insert_text((56, 94), "Original sentence", fontsize=14)
        if crop:
            page.set_cropbox((50, 40, 410, 310))
        if rotated:
            page.set_rotation(90)
        if read_only:
            data = pdf.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="fixture-owner",
                permissions=pymupdf.PDF_PERM_PRINT,
            )
        else:
            data = pdf.tobytes()
        return PdfDocument.from_bytes(data)


def _window(qtbot: QtBot, tmp_path: Path, document: PdfDocument) -> tuple[MainWindow, QAction]:
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda widget: widget.set_document(None))
    window.resize(1024, 740)
    window.show()
    window.activateWindow()
    action = window.findChild(QAction, "addTextAction")
    assert action is not None and not action.isEnabled()
    window.set_document(document)
    qtbot.waitUntil(lambda: window.isActiveWindow() and window.view.viewport().isVisible())
    window.view.goto_page(0)
    return window, action


def _viewport(window: MainWindow, x: float, y: float) -> QPoint:
    return window.view.mapFromScene(window.view.page_item(0).mapToScene(QPointF(x, y)))


def _click(qtbot: QtBot, window: MainWindow, x: float, y: float) -> None:
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=_viewport(window, x, y))


def test_click_opens_draft_and_one_commit_can_undo_redo_and_reopen(
    qtbot: QtBot, tmp_path: Path
) -> None:
    document = _document(neighbor=True)
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    before = document.render(0, 2).samples
    source_revision = document.revision(0)
    action.trigger()
    assert action.isChecked() and controller.add_text_armed
    _click(qtbot, window, 72, 160)
    assert not action.isChecked() and not controller.add_text_armed
    assert controller.editor is not None and controller.editor.text() == ""
    assert controller._background is None and controller._draft_frame is not None
    assert controller._draft_frame.rect().width() == pytest.approx(180)
    assert controller._draft_frame.rect().height() == pytest.approx(42)
    assert document.revision(0) == source_revision and not document.can_undo

    ime = QInputMethodEvent()
    ime.setCommitString("新增中文 A12")
    QApplication.sendEvent(window.view, ime)
    assert controller.editor.text() == "新增中文 A12"
    assert document.render(0, 2).samples == before
    assert not document.is_dirty and not document.can_undo
    with qtbot.waitSignal(controller.document_changed) as result:
        qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert result.args == [0]
    assert controller.editor is None and controller._draft_frame is None
    assert document.revision(0) == source_revision + 1 and document.can_undo
    assert {block.text for block in extract_blocks(document, 0)} == {
        "Original sentence",
        "新增中文 A12",
    }
    written = document.render(0, 2).samples
    assert written != before

    qtbot.keyClick(window.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert document.render(0, 2).samples == before and not document.can_undo and document.can_redo
    qtbot.keyClick(window.view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert document.render(0, 2).samples == written and not document.can_redo
    output = tmp_path / "新增文字.pdf"
    assert window._save_to(output)
    with PdfDocument.open(output) as reopened:
        assert reopened.render(0, 2).samples == written
        assert "新增中文 A12" in reopened._pdf[0].get_text().splitlines()
    window.set_document(None)


def test_reverse_drag_is_normalized_and_clipped_on_zoomed_cropbox(
    qtbot: QtBot, tmp_path: Path
) -> None:
    document = _document(crop=True)
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    crop = tuple(document._pdf[0].cropbox)
    window.view.set_zoom(1.25)
    action.trigger()
    start = _viewport(window, 142, 146)
    end = _viewport(window, -22, 62)
    qtbot.mousePress(window.view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(window.view.viewport(), end)
    assert controller.editor is None and not document.can_undo
    assert controller._placement_outline is not None
    preview = controller._placement_outline.rect()
    expected = (0, 62, 142, 146)
    assert preview.getCoords() == pytest.approx(expected, abs=0.6)
    assert controller._placement_outline.pen().style() == Qt.PenStyle.DashLine
    qtbot.mouseRelease(window.view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert not action.isChecked() and controller._placement_outline is None
    assert controller._draft_frame is not None
    assert controller._draft_frame.rect().getCoords() == pytest.approx(expected, abs=0.6)

    qtbot.keyClicks(window.view, "Crop note")
    assert controller.editor is not None
    preview_origin = controller.editor.positioned_runs()[0]
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert controller.editor is None
    (placed,) = extract_blocks(document, 0)
    assert placed.text == "Crop note" and tuple(document._pdf[0].cropbox) == crop
    assert placed.lines[0].spans[0].chars[0].origin == pytest.approx(
        (preview_origin.x, preview_origin.baseline), abs=0.03
    )
    window.set_document(None)


def test_empty_and_cancelled_boxes_do_not_create_pdf_history(qtbot: QtBot, tmp_path: Path) -> None:
    document = _document()
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    original = document.render(0, 2).samples
    action.trigger()
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert not action.isChecked() and not controller.add_text_armed and controller.editor is None

    action.trigger()
    _click(qtbot, window, 445, 328)
    assert controller._draft_frame is not None
    assert controller._draft_frame.rect().getCoords() == pytest.approx(
        (445, 328, 480, 360), abs=0.6
    )
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)

    action.trigger()
    _click(qtbot, window, 470, 349)
    assert controller.editor is not None and controller._draft_frame is not None
    assert controller._draft_frame.rect().getCoords() == pytest.approx(
        (456, 340, 480, 360), abs=0.6
    )
    qtbot.keyClicks(window.view, "   ")
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert controller.editor is None and controller._draft_frame is None

    action.trigger()
    _click(qtbot, window, 80, 90)
    qtbot.keyClicks(window.view, "Discard this draft")
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert controller.editor is None and controller._draft_frame is None
    assert document.render(0, 2).samples == original and not document.can_undo
    assert not document.is_dirty
    window.set_document(None)


@pytest.mark.parametrize(
    ("end", "expected"),
    [((223, 222), (85, 222, 223, 264)), ((85, 145), (85, 145, 265, 222))],
)
def test_axis_drag_preserves_the_supplied_dimension(
    qtbot: QtBot,
    tmp_path: Path,
    end: tuple[int, int],
    expected: tuple[int, int, int, int],
) -> None:
    document = _document()
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    action.trigger()
    qtbot.mousePress(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_viewport(window, 85, 222)
    )
    qtbot.mouseMove(window.view.viewport(), _viewport(window, *end))
    assert controller._placement_outline is not None
    assert controller._placement_outline.rect().getCoords() == pytest.approx(expected, abs=0.6)
    qtbot.mouseRelease(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_viewport(window, *end)
    )
    assert controller._draft_frame is not None
    assert controller._draft_frame.rect().getCoords() == pytest.approx(expected, abs=0.6)
    assert not action.isChecked() and not document.can_undo
    window.set_document(None)


def test_reset_during_drag_clears_tool_and_temporary_outline(qtbot: QtBot, tmp_path: Path) -> None:
    document = _document()
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    action.trigger()
    qtbot.mousePress(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_viewport(window, 45, 64)
    )
    qtbot.mouseMove(window.view.viewport(), _viewport(window, 210, 150))
    assert controller._placement_outline is not None and not document.can_undo
    window.set_document(None)
    qtbot.mouseRelease(window.view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(100, 110))
    assert not action.isChecked() and not action.isEnabled() and not controller.add_text_armed
    assert controller._placement_outline is None and controller.editor is None


@pytest.mark.parametrize("read_only", [False, True])
def test_uneditable_pages_do_not_open_new_drafts(
    qtbot: QtBot, tmp_path: Path, read_only: bool
) -> None:
    document = _document(rotated=not read_only, read_only=read_only)
    window, action = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    if read_only:
        assert not action.isEnabled()
        controller.open_new(0, (30, 36, 150, 80))
        assert "只读" in window.statusBar().currentMessage()
    else:
        action.trigger()
        _click(qtbot, window, 55, 58)
        assert "旋转" in window.statusBar().currentMessage()
    assert not action.isChecked() and controller.editor is None and not document.can_undo
    assert not document.is_dirty
    window.set_document(None)


def test_covering_existing_text_is_refused_and_keeps_new_draft(
    qtbot: QtBot, tmp_path: Path
) -> None:
    document = _document(neighbor=True)
    window, _ = _window(qtbot, tmp_path, document)
    controller = window.text_editing
    before = document.render(0, 2).samples
    controller.open_new(0, (56, 80, 220, 132))
    assert controller.editor is not None
    qtbot.keyClicks(window.view, "Overlay candidate")
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert controller.editor is not None and controller.editor.text() == "Overlay candidate"
    assert "覆盖相邻段落" in window.statusBar().currentMessage()
    assert document.render(0, 2).samples == before and not document.can_undo
    window.set_document(None)
