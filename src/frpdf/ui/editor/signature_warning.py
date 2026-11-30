"""Confirm the consequences of editing a digitally signed PDF."""

from weakref import WeakSet

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox, QWidget

from frpdf.core.document import PdfDocument


class SignatureWarning(QObject):
    """Remember consent for each open document until that document is released."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._owner = parent
        self._accepted: WeakSet[PdfDocument] = WeakSet()

    def allow_edit(self, document: PdfDocument) -> bool:
        """Ask before the first edit that would invalidate existing signatures."""
        if document in self._accepted or not document.has_signatures:
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.warning(
            self._owner,
            self.tr("数字签名将失效"),
            self.tr("此 PDF 含有数字签名。修改或重新保存会使现有签名失效。是否继续？"),
            buttons.Yes | buttons.No,
            buttons.No,
        )
        if answer != buttons.Yes:
            return False
        self._accepted.add(document)
        return True
