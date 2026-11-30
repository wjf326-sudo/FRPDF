"""Verify the tools menu, start-screen entry and the real card routes."""

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import QComboBox, QDialog, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from frpdf.ui.main_window import MainWindow
from frpdf.ui.tool_center import ToolCenter
from frpdf.ui.tool_dialog import ToolDialog


def test_tool_center_can_open_without_a_document(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    window.show()
    home = window.findChild(QPushButton, "toolCenterButton")
    action = window.findChild(QAction, "toolCenterAction")
    assert home is not None and action is not None and action.isEnabled()
    assert window.document is None

    qtbot.mouseClick(home, Qt.MouseButton.LeftButton)
    center = window.findChild(ToolCenter, "toolCenter")
    assert center is not None and center.isVisible()
    center.close()
    assert not center.isVisible()
    action.trigger()
    assert center.isVisible() and window.findChildren(ToolCenter) == [center]
    assert window.close() and not center.isVisible()


def test_tool_cards_open_each_corresponding_dialog(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from frpdf.ui import tool_dialog

    active: list[tuple[str, tool_dialog.ToolDialog]] = []
    dialog_type = tool_dialog.ToolDialog

    def remember_dialog(
        tool: str,
        parent: QWidget | None = None,
        *,
        compression_preset: str = "recommended",
        output_directory: Path | None = None,
    ) -> ToolDialog:
        result = dialog_type(
            tool, parent, compression_preset=compression_preset, output_directory=output_directory
        )
        active.append((tool, result))
        return result

    monkeypatch.setattr(tool_dialog, "ToolDialog", remember_dialog)
    center = ToolCenter()
    qtbot.addWidget(center)
    center.show()
    expected = (
        "merge",
        "split",
        "extract",
        "rotate",
        "compress",
        "to-images",
        "to-word",
        "to-excel",
    )
    for tool in expected:
        card = center.findChild(QPushButton, f"{tool}ToolCard")
        assert card is not None and card.accessibleName() and card.accessibleDescription()
        if tool == expected[0]:
            card.setFocus()
            qtbot.keyClick(card, Qt.Key.Key_Space)
        else:
            qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
        opened_tool, dialog = active[-1]
        assert opened_tool == tool and dialog.isVisible()
        dialog.close()
    assert tuple(tool for tool, _ in active) == expected


def test_changed_tool_defaults_apply_to_the_next_dialog(qtbot: QtBot) -> None:
    center = ToolCenter(compression_preset="lossless")
    qtbot.addWidget(center)
    center.show()
    card = center.findChild(QPushButton, "compressToolCard")
    assert card is not None
    qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
    first = center.findChild(ToolDialog)
    assert first is not None
    current = first.findChild(QComboBox, "toolCompressionPreset")
    assert current is not None and current.currentData() == "lossless"
    current.setCurrentIndex(current.findData("custom"))
    center.set_defaults(compression_preset="strong", output_directory=None)
    assert current.currentData() == "custom"
    first.close()

    qtbot.waitUntil(lambda: center.findChild(ToolDialog) is None)
    qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
    second = center.findChild(ToolDialog)
    assert second is not None
    current = second.findChild(QComboBox, "toolCompressionPreset")
    assert current is not None and current.currentData() == "strong"


def test_app_close_respects_tool_dialog_that_is_cancelling(qtbot: QtBot, tmp_path: Path) -> None:
    class ClosingToolDialog(QDialog):
        can_close = False

        def closeEvent(self, event: QCloseEvent) -> None:
            if self.can_close:
                super().closeEvent(event)
            else:
                event.ignore()

    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    window.show()
    action = window.findChild(QAction, "toolCenterAction")
    assert action is not None
    action.trigger()
    center = window.findChild(ToolCenter, "toolCenter")
    assert center is not None
    tool = ClosingToolDialog(center)
    tool.open()
    try:
        assert not window.close()
        assert window.isVisible() and center.isVisible() and tool.isVisible()
    finally:
        tool.can_close = True
    assert window.close()
    assert not center.isVisible() and not tool.isVisible()
