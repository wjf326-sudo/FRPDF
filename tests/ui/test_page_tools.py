"""Exercise page actions through the real editor window and selection model."""

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QItemSelectionModel, QSettings
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QInputDialog, QListView, QMessageBox
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.ui.main_window import MainWindow


def test_page_range_parser_preserves_document_order() -> None:
    assert parse_page_ranges("4, 1-2, 2, 5-", 6) == (0, 1, 3, 4, 5)
    for text in ("", "0", "1-7", "-", "3-2", "1,,3", "2.5"):
        with pytest.raises(ValueError):
            parse_page_ranges(text, 6)


def test_selected_page_actions_and_insert_history(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pymupdf.open() as source:
        for index in range(3):
            source.new_page(width=200 + 10 * index, height=400).insert_text(
                (35, 62), f"PAGE {index + 1}"
            )
        document = PdfDocument.from_bytes(source.tobytes())

    def clean_up(widget: MainWindow) -> None:
        if widget.document is not None:
            widget.document.mark_saved()

    def unexpected_warning(parent: object, title: str, message: str) -> None:
        pytest.fail(f"{title} — {message}")

    monkeypatch.setattr(QMessageBox, "warning", unexpected_warning)
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=clean_up)
    window.show()
    window.set_document(document)
    thumbs = window.findChild(QListView, "thumbnailList")
    rotate = window.findChild(QAction, "rotatePagesRightAction")
    insert = window.findChild(QAction, "insertBlankPageAction")
    insert_pdf = window.findChild(QAction, "insertPdfPagesAction")
    extract = window.findChild(QAction, "extractPagesAction")
    undo = window.findChild(QAction, "undoAction")
    redo = window.findChild(QAction, "redoAction")
    assert thumbs and rotate and insert and insert_pdf and extract and undo and redo

    thumbs.selectionModel().select(
        thumbs.model().index(2, 0), QItemSelectionModel.SelectionFlag.Select
    )
    rotate.trigger()
    assert [document.page_size(index) for index in range(3)] == [(400, 200), (210, 400), (400, 220)]
    insert.trigger()
    assert document.page_count == 4 and document.page_size(1) == (400, 200)
    assert window.view.page_index == 1
    undo.trigger()
    assert document.page_count == 3
    redo.trigger()
    assert document.page_count == 4

    source_path = tmp_path / "插页 来源.pdf"
    with pymupdf.open() as source:
        source.new_page().insert_text((45, 50), "SKIP THIS PAGE")
        source.new_page().insert_text((45, 50), "INSERT THIS PAGE")
        source.save(source_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source_path), ""))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("2", True))
    insertion_point = window.view.page_index + 1
    insert_pdf.trigger()
    assert document.page_count == 5
    assert window.view.page_index == insertion_point
    assert document.search_page(insertion_point, "INSERT THIS PAGE")

    document_views = window.view.page_index, document.page_count
    target = tmp_path / "提取页面.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    extract.trigger()
    with pymupdf.open(target) as result:
        assert result.page_count == 1
    assert (window.view.page_index, document.page_count) == document_views


def test_extract_then_remove_is_undoable_and_requires_successful_export(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = tmp_path / "保留原件.pdf"
    output = tmp_path / "已提取.pdf"
    with pymupdf.open() as pdf:
        for text in ("FIRST PAGE", "SECOND PAGE"):
            pdf.new_page().insert_text((40, 50), text)
        pdf.save(original)
    original_bytes = original.read_bytes()
    document = PdfDocument.open(original)
    warnings: list[str] = []

    def clear_dirty_state(window: MainWindow) -> None:
        if window.document is not None:
            window.document.mark_saved()

    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: warnings.append(text))
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=clear_dirty_state)
    window.set_document(document)
    extract_remove = window.findChild(QAction, "extractAndRemovePagesAction")
    rotate = window.findChild(QAction, "rotatePagesRightAction")
    undo = window.findChild(QAction, "undoAction")
    redo = window.findChild(QAction, "redoAction")
    assert extract_remove and rotate and undo and redo

    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(original), ""))
    extract_remove.trigger()
    assert warnings and document.page_count == 2 and not document.is_dirty
    assert original.read_bytes() == original_bytes

    def choose_after_rotation(*args: object) -> tuple[str, str]:
        rotate.trigger()
        return str(output), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_after_rotation)
    extract_remove.trigger()
    assert "文档已变化" in warnings[-1]
    assert not output.exists() and document.page_count == 2
    undo.trigger()

    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    extract_remove.trigger()
    with pymupdf.open(output) as exported:
        assert exported.page_count == 1 and exported[0].get_text().strip() == "FIRST PAGE"
    assert document.page_count == 1 and document.search_page(0, "SECOND PAGE")
    assert document.is_dirty and not extract_remove.isEnabled()
    undo.trigger()
    assert document.page_count == 2 and not document.is_dirty
    redo.trigger()
    assert document.page_count == 1 and original.read_bytes() == original_bytes
