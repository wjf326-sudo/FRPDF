"""Exercise the window and command-line PDF opening entry points."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QCoreApplication, QMimeData, QPoint, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLabel, QMenu, QMessageBox
from pytestqt.qtbot import QtBot

from frpdf import app
from frpdf.__main__ import main
from frpdf.ui.main_window import MainWindow


def _write_pdf(path: Path, *, password: str | None = None, read_only: bool = False) -> Path:
    with pymupdf.open() as source:
        source.new_page().insert_text((32, 72), "FRPDF")
        if password is None:
            source.save(path)
        else:
            source.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw=password,
                owner_pw="owner-only",
                permissions=pymupdf.PDF_PERM_PRINT if read_only else pymupdf.PDF_PERM_MODIFY,
            )
    return path


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    captured: list[str] = []

    def capture(parent: object, title: str, text: str) -> QMessageBox.StandardButton:
        captured.append(text)
        return QMessageBox.StandardButton.Ok

    for method in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, method, capture)
    return captured


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = QSettings(str(tmp_path / "reader.ini"), QSettings.Format.IniFormat)
    instance = MainWindow(settings=settings)
    qtbot.addWidget(instance)
    instance.show()
    return instance


def _file_actions(window: MainWindow) -> tuple[QAction, QMenu]:
    action = window.findChild(QAction, "openFileAction")
    recents = window.findChild(QMenu, "recentFilesMenu")
    assert action is not None and recents is not None
    return action, recents


def _visible_text(window: MainWindow, messages: list[str]) -> str:
    labels = [label.text() for label in window.findChildren(QLabel) if label.isVisible()]
    return "\n".join(
        (window.windowTitle(), window.statusBar().currentMessage(), *labels, *messages)
    )


def test_file_menu_opens_unicode_and_recents_are_unique_and_reopenable(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = _write_pdf(tmp_path / "中文 阅读.pdf")
    second = _write_pdf(tmp_path / "第二份.pdf")
    action, recents = _file_actions(window)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(sample), ""))

    action.trigger()
    assert window.document is not None and window.document.path == sample
    assert sample.name in window.windowTitle()
    assert window.open_path(second)
    assert window.open_path(sample)
    subfolder = tmp_path / "subfolder"
    subfolder.mkdir()
    assert window.open_path(subfolder / ".." / sample.name)
    entries = [entry for entry in recents.actions() if entry.isEnabled()]
    names = [entry.text() for entry in entries]
    assert sum(sample.name in label for label in names) == 1
    assert sum(second.name in label for label in names) == 1
    assert sample.name in names[0]

    next(entry for entry in entries if second.name in entry.text()).trigger()
    assert window.document is not None and window.document.path == second

    # A fresh window shares the recent list via an explicitly isolated INI file.
    settings = QSettings(str(tmp_path / "reader.ini"), QSettings.Format.IniFormat)
    reloaded = MainWindow(settings=settings)
    try:
        _, reloaded_recents = _file_actions(reloaded)
        assert second.name in reloaded_recents.actions()[0].text()
    finally:
        reloaded.close()


@pytest.mark.filterwarnings(
    "ignore:Function.*QDragEnterEvent.*is marked as deprecated:DeprecationWarning"
)
def test_drop_opens_local_pdf_and_ignores_non_local_urls(
    window: MainWindow, tmp_path: Path
) -> None:
    sample = _write_pdf(tmp_path / "拖放 文档.pdf")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(sample))])
    mouse = Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier
    action = Qt.DropAction.CopyAction
    # QPoint works on Qt 6.8 as well as on versions with the QPointF overload.
    enter = QDragEnterEvent(QPoint(25, 25), action, mime, mouse, modifiers)
    QCoreApplication.sendEvent(window, enter)
    assert enter.isAccepted()

    drop = QDropEvent(QPointF(25, 25), action, mime, mouse, modifiers)
    QCoreApplication.sendEvent(window, drop)
    assert drop.isAccepted()
    assert window.document is not None and window.document.path == sample
    original = window.document

    mime.setUrls([QUrl("https://example.invalid/document.pdf")])
    invalid = QDragEnterEvent(QPoint(25, 25), action, mime, mouse, modifiers)
    QCoreApplication.sendEvent(window, invalid)
    assert not invalid.isAccepted()
    assert window.document is original


def test_wrong_password_and_cancel_preserve_open_document(
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert window.open_path(_write_pdf(tmp_path / "原文档.pdf"))
    original = window.document
    protected = _write_pdf(tmp_path / "密码文档.pdf", password="open-secret")
    replies = iter((("wrong-password", True), ("", False)))
    prompts: list[str] = []

    def respond(parent: object, title: str, prompt: str, mode: object) -> tuple[str, bool]:
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr(QInputDialog, "getText", respond)

    assert not window.open_path(protected)
    assert window.document is original and original is not None and not original.is_closed
    assert len(prompts) == 2 and "不正确" in prompts[-1]
    _, recents = _file_actions(window)
    assert all(protected.name not in entry.text() for entry in recents.actions())


def test_password_opens_read_only_and_repaired_document_reports_warning(
    window: MainWindow,
    tmp_path: Path,
    messages: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protected = _write_pdf(tmp_path / "受限.pdf", password="open-secret", read_only=True)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("open-secret", True))
    assert window.open_path(protected)
    assert window.document is not None and window.document.is_read_only
    assert "只读" in _visible_text(window, messages)

    original = _write_pdf(tmp_path / "original.pdf").read_bytes()
    repaired = tmp_path / "损坏但可修复.pdf"
    repaired.write_bytes(original[: original.rindex(b"startxref")])
    messages.clear()
    assert window.open_path(repaired)
    assert window.document is not None and window.document.is_repaired
    assert "修复" in _visible_text(window, messages)


def test_cli_forwards_file_path_without_splitting_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = _write_pdf(tmp_path / "命令行 文档.pdf")
    submitted: list[Path | None] = []

    def run(path: Path | None = None) -> int:
        submitted.append(path)
        return 0

    monkeypatch.setattr(app, "run", run)
    assert main([str(sample)]) == 0
    assert submitted == [sample]
