"""Display the guide shipped with the application."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout, QWidget

from frpdf.resources import resource_file

logger = logging.getLogger(__name__)
_GUIDE = "docs/user-guide.md"


class UserGuideDialog(QDialog):
    """Open a selectable copy of the offline help text."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("userGuideDialog")
        self.setWindowTitle(self.tr("FRPDF 用户指南"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(700, 550)

        layout = QVBoxLayout(self)
        guide = QTextBrowser()
        guide.setObjectName("userGuideText")
        guide.setAccessibleName(self.tr("用户指南内容"))
        guide.setOpenLinks(False)
        path = resource_file(_GUIDE, checkout_path=_GUIDE)
        if path is not None:
            try:
                guide.setMarkdown(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError):
                logger.warning("无法读取 FRPDF 用户指南", exc_info=True)
        if guide.document().isEmpty():
            guide.setPlainText(self.tr("找不到随程序提供的用户指南。"))
        layout.addWidget(guide, 1)

        buttons = QDialogButtonBox()
        close = buttons.addButton(self.tr("关闭"), QDialogButtonBox.ButtonRole.RejectRole)
        close.setObjectName("closeUserGuide")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        guide.setFocus()
