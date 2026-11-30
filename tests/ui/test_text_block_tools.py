"""Verify paragraph selection and transactions through viewer gestures."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QAction
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.text_model import TextBlock, extract_blocks
from frpdf.ui.main_window import MainWindow


@pytest.fixture
def text_page(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=600, height=450)
        page.draw_rect((36, 48, 570, 238), fill=(0.9, 0.85, 0.6), color=None)
        page.insert_text(
            (75, 92), "These words will\nfit on one line", fontsize=16, lineheight=1.15
        )
        page.insert_text((75, 340), "Neighbor stays here", fontsize=14)
        pdf.new_page(width=600, height=450).insert_text((90, 140), "Second page")
        document = PdfDocument.from_bytes(pdf.tobytes())
    window = MainWindow(QSettings(str(tmp_path / "block-tools.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda widget: widget.set_document(None))
    window.resize(1140, 820)
    window.show()
    window.activateWindow()
    window.set_document(document)
    qtbot.waitUntil(window.isActiveWindow)
    window.findChild(QAction, "editModeAction").setChecked(True)
    window.view.goto_page(0)
    return window


def _point(window: MainWindow, x: float, y: float) -> QPoint:
    page = window.view.page_item(0)
    return window.view.mapFromScene(page.mapToScene(QPointF(x, y)))


def _target(window: MainWindow) -> TextBlock:
    return next(block for block in extract_blocks(window.document, 0) if "These" in block.text)


def _select(qtbot: QtBot, window: MainWindow, block: TextBlock) -> None:
    left, top, _, bottom = block.lines[0].bbox
    qtbot.mouseClick(
        window.view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=_point(window, left + 8, (top + bottom) / 2),
    )
    assert window.text_editing.editor is None
    assert window.text_block_tools._block == block


def _drag(qtbot: QtBot, window: MainWindow, start: QPoint, end: QPoint) -> None:
    viewport = window.view.viewport()
    qtbot.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(viewport, end)
    qtbot.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=end)


def _history(qtbot: QtBot, window: MainWindow, key: Qt.Key) -> None:
    qtbot.keyClick(window.view, key, Qt.KeyboardModifier.ControlModifier)


def test_move_border_then_delete_and_restore_each_step(qtbot: QtBot, text_page: MainWindow) -> None:
    window = text_page
    document = window.document
    assert document is not None
    block = _target(window)
    original = document.render(0, 2).samples
    peer = document.render(1, 2).samples
    _select(qtbot, window, block)
    center_x = (block.bbox[0] + block.bbox[2]) / 2
    y = block.bbox[1]
    _drag(qtbot, window, _point(window, center_x, y), _point(window, center_x + 51, y + 32))
    moved_block = _target(window)
    assert moved_block.bbox[0] == pytest.approx(block.bbox[0] + 51, abs=1)
    assert moved_block.lines[0].baseline == pytest.approx(block.lines[0].baseline + 32, abs=1)
    assert moved_block.text == block.text and document.revision(0) == 1
    moved = document.render(0, 2).samples
    assert moved != original

    _select(qtbot, window, moved_block)
    qtbot.keyClick(window.view, Qt.Key.Key_Delete)
    deleted = document.render(0, 2).samples
    assert deleted != moved
    assert [item.text for item in extract_blocks(document, 0)] == ["Neighbor stays here"]
    assert document.revision(0) == 2
    _history(qtbot, window, Qt.Key.Key_Z)
    assert document.render(0, 2).samples == moved
    _history(qtbot, window, Qt.Key.Key_Z)
    assert document.render(0, 2).samples == original and not document.can_undo
    _history(qtbot, window, Qt.Key.Key_Y)
    assert document.render(0, 2).samples == moved
    _history(qtbot, window, Qt.Key.Key_Y)
    assert document.render(0, 2).samples == deleted and not document.can_redo
    assert document.render(1, 2).samples == peer


@pytest.mark.parametrize("edge", ["left", "right"])
def test_width_handles_reflow_original_lines_and_undo(
    qtbot: QtBot, text_page: MainWindow, edge: str
) -> None:
    window = text_page
    document = window.document
    assert document is not None
    block = _target(window)
    assert len(block.lines) == 2
    original = document.render(0, 2).samples
    _select(qtbot, window, block)
    left, top, right, bottom = block.bbox
    y = (top + bottom) / 2
    start, end = (left, left - 67) if edge == "left" else (right, right + 145)
    expected_left = end if edge == "left" else left
    _drag(qtbot, window, _point(window, start, y), _point(window, end, y))
    assert window.text_editing.editor is None and document.revision(0) == 1
    edited = _target(window)
    assert edited.bbox[0] == pytest.approx(expected_left, abs=1)
    assert edited.lines[0].baseline == pytest.approx(block.lines[0].baseline, abs=0.02)
    assert " ".join(edited.text.split()) == "These words will fit on one line"
    if edge == "right":
        assert len(edited.lines) == 1
    applied = document.render(0, 2).samples
    _history(qtbot, window, Qt.Key.Key_Z)
    assert document.render(0, 2).samples == original and not document.can_undo
    _history(qtbot, window, Qt.Key.Key_Y)
    assert document.render(0, 2).samples == applied and not document.can_redo


def test_escape_cancels_drag_and_reader_click_does_not_select(
    qtbot: QtBot, text_page: MainWindow
) -> None:
    window = text_page
    document = window.document
    assert document is not None
    block = _target(window)
    _select(qtbot, window, block)
    x = (block.bbox[0] + block.bbox[2]) / 2
    y = block.bbox[1]
    qtbot.mousePress(window.view.viewport(), Qt.MouseButton.LeftButton, pos=_point(window, x, y))
    qtbot.mouseMove(window.view.viewport(), _point(window, x + 40, y + 20))
    assert window.text_block_tools._drag is not None
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    qtbot.mouseRelease(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_point(window, x + 40, y + 20)
    )
    assert window.text_block_tools._block is None and not document.can_undo
    window.findChild(QAction, "editModeAction").setChecked(False)
    qtbot.mouseClick(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=_point(window, x, y + 4)
    )
    assert window.text_block_tools._block is None
