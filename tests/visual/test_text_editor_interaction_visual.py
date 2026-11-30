"""Measure actual editor commits and history over a patterned background."""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtGui import QAction, QInputMethodEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.geometry import edit_region_pixels
from frpdf.ui.main_window import MainWindow
from frpdf.visual_report import DPI, VisualDiff, capture, compare, write_report

pytestmark = pytest.mark.visual

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "reports" / "visual" / "m6"
ORIGINAL = "OLD PATTERN TEXT 789"
REPLACEMENT = "编辑42"
NEIGHBOR = "KEEP NEAR"
PEER = "SECOND PAGE UNCHANGED"


@pytest.fixture(scope="module")
def interface_report() -> Iterator[list[tuple[str, VisualDiff]]]:
    recorded: list[tuple[str, VisualDiff]] = []
    yield recorded
    if recorded:
        write_report(REPORT, recorded)


def _patterned_source(*, with_text: bool) -> bytes:
    picture = Image.new("RGB", (360, 98), (224, 239, 251))
    drawing = ImageDraw.Draw(picture)
    for x in range(-30, picture.width, 18):
        drawing.line((x, 0, x + 30, picture.height), fill=(159, 197, 222), width=1)
    image_data = BytesIO()
    picture.save(image_data, format="PNG")

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=440, height=310)
        page.insert_image(pymupdf.Rect(42, 65, 400, 162), stream=image_data.getvalue())
        page.draw_line((43, 107), (399, 113), color=(0.17, 0.31, 0.45), width=0.4)
        if with_text:
            page.insert_text((56, 110), ORIGINAL, fontsize=20)
        page.insert_text((56, 147), NEIGHBOR, fontsize=12, render_mode=2, border_width=0.03)
        peer = pdf.new_page(width=440, height=310)
        peer.insert_text((52, 85), PEER, fontsize=13)
        return pdf.tobytes(garbage=3, deflate=True)


def _click_text(qtbot: QtBot, window: MainWindow) -> None:
    viewport = window.view.viewport()
    local = window.view.page_item(0).mapToScene(QPointF(81, 105))
    point = window.view.mapFromScene(local)
    assert viewport.rect().contains(point)
    qtbot.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=point)
    qtbot.waitUntil(lambda: window.text_editing.editor is not None)


def _history_step(qtbot: QtBot, window: MainWindow, document: PdfDocument, key: Qt.Key) -> None:
    revision = document.revision(0)
    action = window.findChild(QAction, "undoAction" if key == Qt.Key.Key_Z else "redoAction")
    assert action is not None and action.isEnabled()
    qtbot.keyClick(window.view, key, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: document.revision(0) != revision)


def test_visual_editor_replace_and_undo_redo_preserve_pattern(
    qtbot: QtBot,
    tmp_path: Path,
    interface_report: list[tuple[str, VisualDiff]],
) -> None:
    source = tmp_path / "patterned-editor.pdf"
    original_bytes = _patterned_source(with_text=True)
    source.write_bytes(original_bytes)
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda _widget: window.set_document(None))
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    assert window.open_path(source)
    document = window.view.document
    assert document is not None
    qtbot.waitUntil(lambda: window.view.viewport().isVisible())

    try:
        original_page = document._pdf[0]
        original_image = capture(original_page)
        original_text = original_page.get_text()
        original_rect = original_page.rect
        (old_box,) = original_page.search_for(ORIGINAL)
        (neighbor_box,) = original_page.search_for(NEIGHBOR)
        peer_image = capture(document._pdf[1])
        peer_text = document._pdf[1].get_text()
        assert PEER in peer_text

        _click_text(qtbot, window)
        editor = window.text_editing.editor
        assert editor is not None and editor.text() == ORIGINAL
        viewport = window.view.viewport()
        qtbot.keyClick(viewport, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        assert editor.textCursor().hasSelection()
        entered = QInputMethodEvent()
        entered.setCommitString(REPLACEMENT)
        assert QApplication.sendEvent(window.view, entered)
        qtbot.waitUntil(lambda: editor.text() == REPLACEMENT)
        assert not document.can_undo and not document.is_dirty

        qtbot.keyClick(viewport, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: document.can_undo and window.text_editing.editor is None)
        changed_page = document._pdf[0]
        changed_text = changed_page.get_text()
        changed_image = capture(changed_page)
        assert REPLACEMENT in changed_text and ORIGINAL not in changed_text
        (new_box,) = changed_page.search_for(REPLACEMENT)
        (unchanged_neighbor,) = changed_page.search_for(NEIGHBOR)
        assert tuple(unchanged_neighbor) == pytest.approx(tuple(neighbor_box), abs=0.5)
        edit = compare(original_image, changed_image, original_rect, tuple(old_box | new_box))
        interface_report.append(("界面提交：图案上的文字替换", edit))
        assert edit.inside_changed > 0 and edit.outside_changed == 0 and edit.passed

        # Towards the right, the original text reached farther than its replacement.
        # The now-exposed underlying image and line must match the independently authored page.
        right = tuple(
            edit_region_pixels(
                (new_box.x1 + 4, old_box.y0, old_box.x1 - 2, old_box.y1), original_rect, DPI / 72
            )
        )
        assert right[0] < right[2]
        with pymupdf.open(stream=_patterned_source(with_text=False), filetype="pdf") as empty:
            expected_pattern = capture(empty[0])
        assert changed_image.crop(right).tobytes() == expected_pattern.crop(right).tobytes()

        _history_step(qtbot, window, document, Qt.Key.Key_Z)
        undone = capture(document._pdf[0])
        interface_report.append(
            ("界面撤销：还原原页", compare(original_image, undone, original_rect, None))
        )
        assert undone.tobytes() == original_image.tobytes()
        assert document._pdf[0].get_text() == original_text and not document.can_undo

        _history_step(qtbot, window, document, Qt.Key.Key_Y)
        redone = capture(document._pdf[0])
        interface_report.append(
            ("界面重做：还原提交态", compare(changed_image, redone, original_rect, None))
        )
        assert redone.tobytes() == changed_image.tobytes()
        assert document._pdf[0].get_text() == changed_text and not document.can_redo

        peer_after = capture(document._pdf[1])
        interface_report.append(
            (
                "界面编辑：另一页保持原像素",
                compare(peer_image, peer_after, document._pdf[1].rect, None),
            )
        )
        assert (
            peer_after.tobytes() == peer_image.tobytes()
            and document._pdf[1].get_text() == peer_text
        )
        assert source.read_bytes() == original_bytes
    finally:
        window.set_document(None)
