"""Exercise the About dialog from FRPDF's Help menu."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextBrowser,
)
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.release_info import ReleaseInfo
from frpdf.ui import about_dialog
from frpdf.ui.main_window import MainWindow

ROOT = Path(__file__).resolve().parents[2]
LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = QSettings(str(tmp_path / "about.ini"), QSettings.Format.IniFormat)
    main = MainWindow(settings)
    qtbot.addWidget(main, before_close_func=lambda item: item.set_document(None))
    main.show()
    main.activateWindow()
    qtbot.waitUntil(main.isActiveWindow)
    return main


def _open_about(qtbot: QtBot, window: MainWindow) -> QDialog:
    action = window.findChild(QAction, "aboutAction")
    assert action is not None and action.isEnabled()
    help_menu = window.findChild(QMenu, "helpMenu")
    assert help_menu is not None and help_menu.menuAction() in window.menuBar().actions()
    assert action in help_menu.actions()

    timed_out: list[bool] = []
    watchdog = QTimer()
    watchdog.setSingleShot(True)

    def release_blocking_dialog() -> None:
        timed_out.append(True)
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.reject()

    watchdog.timeout.connect(release_blocking_dialog)
    watchdog.start(1500)
    try:
        action.trigger()
    finally:
        watchdog.stop()
    assert not timed_out, "Help action must return while the modal About window is open"
    dialog = window.findChild(QDialog, "aboutDialog")
    assert dialog is not None and dialog.isModal()
    qtbot.waitUntil(dialog.isVisible)
    return dialog


def _close_about(qtbot: QtBot, dialog: QDialog) -> None:
    close = dialog.findChild(QPushButton, "closeAbout")
    assert close is not None and close.isVisible()
    qtbot.mouseClick(close, LEFT)
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is not dialog)


def test_about_menu_displays_version_and_closes_without_touching_the_document(
    qtbot: QtBot, window: MainWindow
) -> None:
    with pymupdf.open() as original:
        page = original.new_page(width=230, height=200)
        page.insert_text((22, 50), "About does not edit this page.")
        document = PdfDocument.from_bytes(original.tobytes())
    window.set_document(document)
    before = document.render(0, 2)
    dialog = _open_about(qtbot, window)
    version = dialog.findChild(QLabel, "aboutVersion")
    with (ROOT / "pyproject.toml").open("rb") as stream:
        expected = tomllib.load(stream)["project"]["version"]
    assert version is not None and expected in version.text()
    assert "FRPDF" in dialog.windowTitle()
    _close_about(qtbot, dialog)
    assert window.document is document and document.render(0, 2) == before
    assert not document.is_dirty and not document.can_undo


def test_about_displays_local_read_only_licence_text(qtbot: QtBot, window: MainWindow) -> None:
    dialog = _open_about(qtbot, window)
    project = dialog.findChild(QPlainTextEdit, "projectLicense")
    notices = dialog.findChild(QTextBrowser, "thirdPartyLicenses")
    tabs = dialog.findChild(QTabWidget, "aboutLicenseTabs")
    assert project is not None and project.isReadOnly()
    assert notices is not None and notices.isReadOnly()
    assert tabs is not None and tabs.count() == 2
    assert {tabs.tabText(index) for index in range(tabs.count())} == {
        "第三方许可",
        "FRPDF 许可证",
    }
    for index in range(tabs.count()):
        qtbot.mouseClick(tabs.tabBar(), LEFT, pos=tabs.tabBar().tabRect(index).center())
        assert tabs.currentIndex() == index
    assert not notices.openLinks()
    assert project.toPlainText().strip() == (ROOT / "LICENSE").read_text(encoding="utf-8").strip()
    third_party = notices.toPlainText()
    for component in ("Qt", "PyMuPDF", "pdf2docx", "Noto Sans"):
        assert component in third_party
    for licence in ("LGPL-3.0", "AGPL-3.0", "MIT", "Open Font License"):
        assert licence in third_party
    _close_about(qtbot, dialog)


@pytest.fixture
def opened_urls(monkeypatch: pytest.MonkeyPatch) -> list[QUrl]:
    received: list[QUrl] = []

    def capture(target: QUrl) -> bool:
        received.append(QUrl(target))
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", capture)
    return received


def test_about_configured_https_repository_link_activates_only_after_click(
    qtbot: QtBot,
    window: MainWindow,
    monkeypatch: pytest.MonkeyPatch,
    opened_urls: list[QUrl],
) -> None:
    url = "https://example.invalid/frpdf/source"
    monkeypatch.setattr(about_dialog, "release_info", lambda: ReleaseInfo("9.8.7", url))
    dialog = _open_about(qtbot, window)
    label = dialog.findChild(QLabel, "sourceRepository")
    version = dialog.findChild(QLabel, "aboutVersion")
    assert label is not None and version is not None
    assert "9.8.7" in version.text() and f'href="{url}"' in label.text()
    assert label.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByMouse
    assert not label.openExternalLinks() and not opened_urls
    rect = label.contentsRect()
    prefix = label.text().split("<a ", 1)[0]
    offset = QFontMetrics(label.font()).horizontalAdvance(prefix)
    qtbot.mouseClick(label, LEFT, pos=QPoint(rect.left() + offset + 9, rect.center().y()))
    assert [target.toString() for target in opened_urls] == [url]
    _close_about(qtbot, dialog)


@pytest.mark.parametrize("source", [None, "file:///tmp/unrelated", "http://example.invalid/frpdf"])
def test_about_missing_or_non_https_repository_falls_back_to_local_source(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened_urls: list[QUrl],
    source: str | None,
) -> None:
    checkout = tmp_path / "源码工作目录"
    checkout.mkdir()
    monkeypatch.setattr(
        about_dialog, "release_info", lambda: ReleaseInfo("0.0.1", source, checkout)
    )
    dialog = _open_about(qtbot, window)
    label = dialog.findChild(QLabel, "sourceRepository")
    local = dialog.findChild(QPushButton, "openLocalSource")
    assert label is not None and local is not None and local.isVisible()
    assert "公开源码地址尚未配置" in label.text() and "href=" not in label.text()
    qtbot.mouseClick(label, LEFT)
    assert not opened_urls
    qtbot.mouseClick(local, LEFT)
    assert len(opened_urls) == 1 and Path(opened_urls[0].toLocalFile()) == checkout
    _close_about(qtbot, dialog)


def test_about_uses_frozen_legal_resources_without_a_checkout_button(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened_urls: list[QUrl],
) -> None:
    bundle = tmp_path / "_internal"
    release = bundle / "assets" / "release"
    release.mkdir(parents=True)
    (release / "pyproject.toml").write_text(
        '[project]\nname = "frpdf"\nversion = "7.6.5"\n', encoding="utf-8"
    )
    licenses = bundle / "licenses"
    licenses.mkdir()
    license_sample = "GNU AFFERO GENERAL PUBLIC LICENSE\n本地冻结发行版测试"
    (licenses / "LICENSE").write_text(license_sample, encoding="utf-8")
    (licenses / "THIRD_PARTY_NOTICES.md").write_text(
        "# 本地第三方许可\nQt LGPL-3.0", encoding="utf-8"
    )
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    dialog = _open_about(qtbot, window)
    version = dialog.findChild(QLabel, "aboutVersion")
    repository = dialog.findChild(QLabel, "sourceRepository")
    local = dialog.findChild(QPushButton, "openLocalSource")
    project = dialog.findChild(QPlainTextEdit, "projectLicense")
    third_party = dialog.findChild(QTextBrowser, "thirdPartyLicenses")
    assert version is not None and "7.6.5" in version.text()
    assert repository is not None and "公开源码地址尚未配置" in repository.text()
    assert local is None or not local.isVisible()
    assert project is not None and project.toPlainText().strip() == license_sample
    assert third_party is not None and "本地第三方许可" in third_party.toPlainText()
    assert not opened_urls
    _close_about(qtbot, dialog)
