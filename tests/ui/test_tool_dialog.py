"""Run toolbox dialogs through real Qt controls and spawned worker processes."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from time import sleep

import pymupdf
import pytest
from docx import Document
from openpyxl import load_workbook
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QDropEvent
from PySide6.QtWidgets import QCheckBox, QFileDialog, QLabel, QLineEdit, QListWidget, QPushButton
from pytestqt.qtbot import QtBot

from frpdf.cli import TOOL_COMMANDS
from frpdf.core.tools.models import Progress, Spec, ToolResult
from frpdf.ui.tool_dialog import ToolDialog


def _pdf(path: Path, marker: str, password: str = "") -> None:
    with pymupdf.open() as pdf:
        for page in range(1, 3):
            pdf.new_page().insert_text((42, 61), f"{marker}-{page}")
        if password:
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="unused-owner-password",
                user_pw=password,
                permissions=pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ASSEMBLE,
            )
        else:
            pdf.save(path)


def _uncooperative(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.write_bytes(b"partial")
    progress.update(1, 2, "已写入临时文件")
    sleep(30)
    return ToolResult((spec.output,))


def test_dialog_merge_preserves_file_details_on_reorder_and_opens_output(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "A.pdf", tmp_path / "B.pdf"
    output = tmp_path / "合并结果.pdf"
    _pdf(first, "A")
    _pdf(second, "B", password="different-reader-password")
    dialog = ToolDialog("merge")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.add_paths([first, second])
    files = dialog.findChild(QListWidget, "toolFiles")
    page_range = dialog.findChild(QLineEdit, "toolFileRange")
    password = dialog.findChild(QLineEdit, "toolFilePassword")
    move_up = dialog.findChild(QPushButton, "toolMoveUp")
    output_field = dialog.findChild(QLineEdit, "toolOutput")
    start = dialog.findChild(QPushButton, "toolStart")
    open_folder = dialog.findChild(QPushButton, "toolOpenFolder")
    assert files and page_range and password and move_up and output_field and start and open_folder

    files.setCurrentRow(0)
    page_range.setText("2")
    files.setCurrentRow(1)
    page_range.setText("1")
    password.setText("different-reader-password")
    assert password.echoMode() == QLineEdit.EchoMode.Password
    drag_data = files.mimeData([files.item(1)])
    assert all(
        b"different-reader-password" not in bytes(drag_data.data(kind))
        for kind in drag_data.formats()
    )
    qtbot.mouseClick(move_up, Qt.MouseButton.LeftButton)
    assert files.item(0).text() == second.name
    assert password.text() == "different-reader-password" and page_range.text() == "1"
    files.setCurrentRow(1)
    assert not password.text() and page_range.text() == "2"

    output_field.setText(str(output))
    qtbot.mouseClick(start, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(open_folder.isEnabled, timeout=15_000)
    with pymupdf.open(output) as pdf:
        assert [page.get_text().strip() for page in pdf] == ["B-1", "A-2"]

    opened: list[QUrl] = []

    def record_url(url: QUrl) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", record_url)
    qtbot.mouseClick(open_folder, Qt.MouseButton.LeftButton)
    assert opened == [QUrl.fromLocalFile(str(tmp_path))]


def test_dialog_drop_and_output_type_follow_current_options(qtbot: QtBot, tmp_path: Path) -> None:
    source = tmp_path / "input.pdf"
    _pdf(source, "input")
    dialog = ToolDialog("extract")
    qtbot.addWidget(dialog)
    dialog.show()
    files = dialog.findChild(QListWidget, "toolFiles")
    output = dialog.findChild(QLineEdit, "toolOutput")
    per_page = dialog.findChild(QCheckBox, "toolEachPage")
    start = dialog.findChild(QPushButton, "toolStart")
    assert files and output and per_page and start
    assert not start.isEnabled()

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    event = QDropEvent(
        QPointF(2, 2),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    files.dropEvent(event)
    assert event.isAccepted() and files.count() == 1
    assert output.text().endswith(".pdf") and start.isEnabled()
    per_page.setChecked(True)
    assert output.text().endswith("input_提取")
    per_page.setChecked(False)
    assert output.text().endswith(".pdf")


def test_tool_output_preference_guides_browse_and_automatic_suggestions(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "输入.pdf"
    _pdf(source, "input")
    preferred = tmp_path / "默认保存"
    preferred.mkdir()
    dialog = ToolDialog("extract", output_directory=preferred)
    qtbot.addWidget(dialog)
    dialog.show()
    output = dialog.findChild(QLineEdit, "toolOutput")
    browse = dialog.findChild(QPushButton, "toolBrowse")
    per_page = dialog.findChild(QCheckBox, "toolEachPage")
    assert output and browse and per_page
    visited: list[Path] = []

    def browse_file(*args: str, **kwargs: object) -> tuple[str, str]:
        visited.append(Path(args[2]))
        return "", ""

    def browse_directory(*args: str) -> str:
        visited.append(Path(args[2]))
        return ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", browse_file)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", browse_directory)
    qtbot.mouseClick(browse, Qt.MouseButton.LeftButton)
    assert visited == [preferred] and not output.text()

    dialog.add_paths([source])
    assert Path(output.text()) == preferred / "输入_提取.pdf"
    per_page.setChecked(True)
    assert Path(output.text()) == preferred / "输入_提取"
    qtbot.mouseClick(browse, Qt.MouseButton.LeftButton)
    assert visited == [preferred, preferred]

    manual = tmp_path / "手动选择"
    output.setText(str(manual))
    per_page.setChecked(False)
    assert Path(output.text()) == manual

    unavailable = ToolDialog("extract", output_directory=tmp_path / "不存在")
    qtbot.addWidget(unavailable)
    unavailable.add_paths([source])
    fallback = unavailable.findChild(QLineEdit, "toolOutput")
    assert fallback is not None and Path(fallback.text()) == tmp_path / "输入_提取.pdf"


def test_word_dialog_converts_two_pdfs_with_independent_ranges_and_password(
    qtbot: QtBot, tmp_path: Path
) -> None:
    first, second = tmp_path / "甲.pdf", tmp_path / "乙.pdf"
    _pdf(first, "first")
    _pdf(second, "second", password="reader-password")
    dialog = ToolDialog("to-word")
    qtbot.addWidget(dialog)
    dialog.show()
    files = dialog.findChild(QListWidget, "toolFiles")
    page_range = dialog.findChild(QLineEdit, "toolFileRange")
    password = dialog.findChild(QLineEdit, "toolFilePassword")
    output = dialog.findChild(QLineEdit, "toolOutput")
    start = dialog.findChild(QPushButton, "toolStart")
    open_folder = dialog.findChild(QPushButton, "toolOpenFolder")
    guidance = dialog.findChild(QLabel, "toolWordGuidance")
    assert files and page_range and password and output and start and open_folder and guidance
    assert guidance.isVisible() and "OCR" in guidance.text() and "OpenCV" in guidance.text()

    dialog.add_paths([first])
    assert Path(output.text()) == tmp_path / "甲_Word.docx"
    page_range.setText("2")
    dialog.add_paths([second])
    folder = tmp_path / "Word"
    assert Path(output.text()) == folder and page_range.isVisible()
    files.setCurrentRow(1)
    page_range.setText("1")
    password.setText("reader-password")

    qtbot.mouseClick(start, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(open_folder.isEnabled, timeout=15_000)
    assert [p.text for p in Document(str(folder / "甲.docx")).paragraphs if p.text] == ["first-2"]
    assert [p.text for p in Document(str(folder / "乙.docx")).paragraphs if p.text] == ["second-1"]
    assert guidance.isVisible()


def test_excel_dialog_creates_workbook_with_selected_options(qtbot: QtBot, tmp_path: Path) -> None:
    source = tmp_path / "文字.pdf"
    _pdf(source, "excel")
    dialog = ToolDialog("to-excel")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.add_paths([source])
    page_range = dialog.findChild(QLineEdit, "toolFileRange")
    output = dialog.findChild(QLineEdit, "toolOutput")
    start = dialog.findChild(QPushButton, "toolStart")
    open_folder = dialog.findChild(QPushButton, "toolOpenFolder")
    assert page_range and output and start and open_folder
    assert Path(output.text()) == tmp_path / "文字_Excel.xlsx"

    for object_name in ("toolExcelBorderless", "toolExcelSingleSheet", "toolExcelTextFallback"):
        checkbox = dialog.findChild(QCheckBox, object_name)
        assert checkbox and checkbox.isVisible() and not checkbox.isChecked()
        checkbox.click()
        assert checkbox.isChecked()
    page_range.setText("2")
    output.setText(str(tmp_path / "评估结果"))

    qtbot.mouseClick(start, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(open_folder.isEnabled, timeout=15_000)
    target = tmp_path / "评估结果.xlsx"
    assert Path(output.text()) == target
    workbook = load_workbook(target, read_only=True)
    try:
        assert workbook.sheetnames == ["转换结果"]
        assert list(workbook.active.values) == [("excel-2",)]
    finally:
        workbook.close()


def test_dialog_close_cancels_running_worker_asynchronously(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "compressed.pdf"
    _pdf(source, "source")
    monkeypatch.setitem(
        TOOL_COMMANDS, "compress", replace(TOOL_COMMANDS["compress"], run=_uncooperative)
    )
    dialog = ToolDialog("compress")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.add_paths([source])
    output_field = dialog.findChild(QLineEdit, "toolOutput")
    start = dialog.findChild(QPushButton, "toolStart")
    status = dialog.findChild(QLabel, "toolStatus")
    assert output_field and start and status
    output_field.setText(str(output))
    qtbot.mouseClick(start, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: status.text() == "已写入临时文件", timeout=15_000)
    assert list(tmp_path.glob(".frpdf-*"))

    heartbeats: list[bool] = []
    timer = QTimer(dialog)
    timer.setInterval(25)
    timer.timeout.connect(lambda: heartbeats.append(True))
    timer.start()
    dialog.close()
    assert dialog.isVisible()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=8_000)
    assert len(heartbeats) >= 3
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))
