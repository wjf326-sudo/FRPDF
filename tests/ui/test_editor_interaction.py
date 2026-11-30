"""Exercise the editable overlay through the main window and viewer input events."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QAction, QHelpEvent, QInputMethodEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QToolBar, QToolTip
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.text_model import Align, extract_blocks
from frpdf.ui.main_window import MainWindow


def _file() -> PdfDocument:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=480, height=360)
        page.draw_rect((30, 70, 400, 160), color=None, fill=(0.93, 0.84, 0.63))
        page.draw_line((40, 118), (290, 120), color=(0.6, 0.3, 0.4))
        page.insert_text((55, 110), "Editable PDF text", fontsize=18)
        page.insert_text((55, 250), "Keep this paragraph", fontsize=14)
        return PdfDocument.from_bytes(pdf.tobytes())


def _window(qtbot: QtBot, tmp_path: Path, document: PdfDocument) -> MainWindow:
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda widget: widget.set_document(None))
    window.show()
    window.activateWindow()
    window.set_document(document)
    qtbot.waitUntil(lambda: window.view.viewport().isVisible())
    qtbot.waitUntil(window.isActiveWindow)
    window.view.goto_page(0)
    return window


def _point(window: MainWindow, x: float, y: float) -> QPoint:
    page = window.view.page_item(0)
    return window.view.mapFromScene(page.mapToScene(QPointF(x, y)))


def _open(qtbot: QtBot, window: MainWindow) -> None:
    qtbot.mouseDClick(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_point(window, 75, 105)
    )
    qtbot.waitUntil(lambda: window.text_editing.editor is not None)


def test_in_place_draft_opens_in_reader_mode_without_mutating_pdf(
    qtbot: QtBot, tmp_path: Path
) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    before = document.render(0, 1.5).samples
    _open(qtbot, window)
    editor = window.text_editing.editor
    assert editor is not None
    assert not window.view.edit_mode
    assert window.view.scene().focusItem() is editor
    assert editor.toPlainText() == "Editable PDF text"
    assert 0 < editor.textCursor().position() < len(editor.toPlainText())
    assert window.text_editing._background is not None
    assert document.render(0, 1.5).samples == before
    assert not document.can_undo
    window.text_editing.cancel()
    assert window.text_editing.editor is None
    assert window.text_editing._background is None
    window.set_document(None)


def test_preedit_and_commit_are_routed_to_the_draft_once(qtbot: QtBot, tmp_path: Path) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    _open(qtbot, window)
    editor = window.text_editing.editor
    assert editor is not None
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    initial = editor.toPlainText()

    preedit = QInputMethodEvent("ceshi", [])
    QApplication.sendEvent(window.view, preedit)
    assert editor.composing
    assert editor.toPlainText() == initial

    commit = QInputMethodEvent()
    commit.setCommitString("测试")
    QApplication.sendEvent(window.view, commit)
    assert not editor.composing
    assert editor.toPlainText() == initial + "测试"
    assert extract_blocks(document, 0)[0].text == initial
    assert not document.is_dirty
    window.set_document(None)
    assert window.text_editing.editor is None


def test_format_toolbar_acts_on_selection_and_then_whole_draft(
    qtbot: QtBot, tmp_path: Path
) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    toolbar = window.findChild(QToolBar, "textFormatToolbar")
    assert toolbar.isHidden()
    _open(qtbot, window)
    assert not toolbar.isHidden()
    editor = window.text_editing.editor
    assert editor is not None
    original = editor.positioned_runs()
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)

    size = toolbar.findChild(QDoubleSpinBox, "textFontSize")
    size.setValue(20.25)
    toolbar.findChild(QAction, "textStyleUnderline").trigger()
    changed = editor.positioned_runs()
    assert editor.textCursor().selectedText() == "Edit"
    assert all(run.style.size == 20.25 and run.style.underline for run in changed[:4])
    assert [run.style for run in changed[4:]] == [run.style for run in original[4:]]

    cursor = editor.textCursor()
    cursor.clearSelection()
    editor.setTextCursor(cursor)
    toolbar.findChild(QAction, "textStyleStrike").trigger()
    assert all(run.style.strike for run in editor.positioned_runs())
    alignment = toolbar.findChild(QComboBox, "textAlignment")
    alignment.activated.emit(alignment.findData(Align.RIGHT.value))
    assert editor.format_state().align is Align.RIGHT
    assert window.view.scene().focusItem() is editor
    assert not document.can_undo
    window.set_document(None)
    assert toolbar.isHidden()


def _type_replacement(qtbot: QtBot, window: MainWindow, replacement: str) -> None:
    qtbot.keyClick(window.view, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClicks(window.view, replacement)


def test_double_click_commit_undo_redo_and_reopen(qtbot: QtBot, tmp_path: Path) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    before = document.render(0, 2).samples
    _open(qtbot, window)
    _type_replacement(qtbot, window, "PDF update")
    editor = window.text_editing.editor
    assert editor is not None and editor.text() == "PDF update"
    positions = [(run.x, run.baseline) for run in editor.positioned_runs() if run.text.strip()]
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert window.text_editing.editor is None
    edited, neighbor = sorted(extract_blocks(document, 0), key=lambda block: block.bbox[1])
    assert [edited.text, neighbor.text] == ["PDF update", "Keep this paragraph"]
    actual = [
        char.origin
        for line in edited.lines
        for span in line.spans
        for char in span.chars
        if char.text.strip()
    ]
    assert len(actual) == len(positions)
    for written, preview in zip(actual, positions, strict=True):
        assert written == pytest.approx(preview, abs=0.02)
    after = document.render(0, 2).samples
    assert before != after
    qtbot.keyClick(window.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert document.render(0, 2).samples == before
    assert not document.can_undo and document.can_redo
    qtbot.keyClick(window.view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert document.render(0, 2).samples == after
    assert document.can_undo and not document.can_redo
    target = tmp_path / "verified.pdf"
    assert window._save_to(target)
    with PdfDocument.open(target) as reopened:
        assert reopened.render(0, 2).samples == after
        assert {block.text for block in extract_blocks(reopened, 0)} == {edited.text, neighbor.text}
    window.set_document(None)


def test_outside_click_commits_and_escape_discards(qtbot: QtBot, tmp_path: Path) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    _open(qtbot, window)
    _type_replacement(qtbot, window, "discard me")
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert window.text_editing.editor is None and not document.can_undo
    _open(qtbot, window)
    _type_replacement(qtbot, window, "keep me")
    qtbot.mouseClick(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_point(window, 390, 200)
    )
    assert window.text_editing.editor is None and document.can_undo
    assert {block.text for block in extract_blocks(document, 0)} == {
        "keep me",
        "Keep this paragraph",
    }
    window.set_document(None)


def test_overlapping_commit_leaves_draft_and_original_intact(qtbot: QtBot, tmp_path: Path) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    before = document.render(0, 2).samples
    _open(qtbot, window)
    editor = window.text_editing.editor
    assert editor is not None
    cursor = editor.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    cursor.insertText("Long draft\n" * 25)
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert window.text_editing.editor is editor and not document.can_undo
    assert document.render(0, 2).samples == before
    assert "无法应用文字更改" in window.statusBar().currentMessage()
    window.set_document(None)


def test_oversize_draft_offers_to_shrink_before_committing(qtbot: QtBot, tmp_path: Path) -> None:
    document = _file()
    window = _window(qtbot, tmp_path, document)
    _open(qtbot, window)
    editor = window.text_editing.editor
    assert editor is not None
    replacement = "A draft that needs a smaller font"
    _type_replacement(qtbot, window, replacement)
    assert "文字超出原区域" in window.statusBar().currentMessage()
    fit = window.findChild(QAction, "fitTextFrameAction")
    assert fit.isVisible() and not document.can_undo
    fit.trigger()
    assert editor.text() == replacement and editor.fits_frame()
    assert not fit.isVisible() and not document.can_undo
    qtbot.keyClick(window.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert window.text_editing.editor is None and document.can_undo
    assert replacement in {item.text for item in extract_blocks(document, 0)}
    window.set_document(None)


def test_tooltip_explains_why_rotated_page_is_read_only(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=480, height=360)
        page.insert_text((70, 130), "Rotated page")
        page.set_rotation(90)
        document = PdfDocument.from_bytes(pdf.tobytes())
    window = _window(qtbot, tmp_path, document)
    window.findChild(QAction, "editModeAction").setChecked(True)
    messages: list[str] = []

    def show_text(_pos: QPoint, reason: str, _widget: object) -> None:
        messages.append(reason)

    monkeypatch.setattr(QToolTip, "showText", show_text)
    point = _point(window, 100, 125)
    viewport = window.view.viewport()
    event = QHelpEvent(QEvent.Type.ToolTip, point, viewport.mapToGlobal(point))
    QApplication.sendEvent(viewport, event)
    assert len(messages) == 1 and "旋转" in messages[0]
    assert not document.can_undo
    window.set_document(None)
