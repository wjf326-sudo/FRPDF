"""Launcher for the PDF tools."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QDialog, QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class ToolCenter(QDialog):
    """Open a separate tool dialog from each keyboard-accessible card."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        compression_preset: str = "recommended",
        output_directory: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.set_defaults(compression_preset=compression_preset, output_directory=output_directory)
        self.setObjectName("toolCenter")
        self.setWindowTitle(self.tr("工具中心"))
        self.resize(620, 424)

        grid = QGridLayout(self)
        grid.setContentsMargins(18, 18, 18, 18)
        grid.setSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        entries = (
            ("merge", self.tr("合并 PDF"), self.tr("调整文件顺序和页码范围")),
            ("split", self.tr("拆分 PDF"), self.tr("按页数、页码范围或书签分段")),
            ("extract", self.tr("提取页面"), self.tr("选择页面并导出为独立文件")),
            ("rotate", self.tr("批量旋转"), self.tr("旋转全部页面或指定页面")),
            ("compress", self.tr("压缩 PDF"), self.tr("选择压缩强度和清理选项")),
            ("to-images", self.tr("转为图片"), self.tr("导出 PNG、JPG、TIFF 或长图")),
            ("to-word", self.tr("PDF 转 Word"), self.tr("将所选页面导出为 DOCX")),
            ("to-excel", self.tr("PDF 转 Excel"), self.tr("提取表格并导出为 XLSX")),
        )
        for index, (tool, title, description) in enumerate(entries):
            card = self._tool_card(tool, title, description)
            row, column = divmod(index, 2)
            grid.addWidget(card, row, column)
            grid.setRowStretch(row, 1)

        self.setStyleSheet(
            """
            QPushButton[toolCard="true"] {
                background-color: palette(base);
                border: 1px solid palette(mid);
                border-radius: 8px;
                padding: 0px;
            }
            QPushButton[toolCard="true"]:hover {
                background-color: palette(alternate-base);
                border-color: palette(highlight);
            }
            QPushButton[toolCard="true"]:focus {
                border: 2px solid palette(highlight);
            }
            """
        )

    def _tool_card(self, tool: str, title: str, description: str) -> QPushButton:
        card = QPushButton(self)
        card.setObjectName(f"{tool}ToolCard")
        card.setProperty("toolCard", True)
        card.setAccessibleName(title)
        card.setAccessibleDescription(description)
        card.setMinimumHeight(82)
        card.clicked.connect(lambda checked=False: self._open_tool(tool))

        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        heading = QLabel(title, card)
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        details = QLabel(description, card)
        details.setWordWrap(True)
        for label in (heading, details):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label)
        return card

    def set_defaults(self, *, compression_preset: str, output_directory: Path | None) -> None:
        """Set initial options for tool dialogs opened from now on."""
        self._compression_preset = compression_preset
        self._output_directory = output_directory

    def _open_tool(self, tool: str) -> None:
        from frpdf.ui.tool_dialog import ToolDialog

        dialog = ToolDialog(
            tool,
            self,
            compression_preset=self._compression_preset,
            output_directory=self._output_directory,
        )
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def closeEvent(self, event: QCloseEvent) -> None:
        dialogs = self.findChildren(QDialog, options=Qt.FindChildOption.FindDirectChildrenOnly)
        for dialog in dialogs:
            if dialog.isVisible() and not dialog.close():
                event.ignore()
                return
        super().closeEvent(event)
