"""Options for a separate PDF export."""

from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QVBoxLayout, QWidget

from frpdf.core.export import EncryptionChoice, SaveOptions


class ExportOptionsDialog(QDialog):
    """Collect options that affect the exported copy."""

    def __init__(self, encrypted: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("导出 PDF"))
        layout = QVBoxLayout(self)

        self._compress = QCheckBox(self.tr("压缩图片（保持画质）"))
        self._compress.setObjectName("exportCompressImages")
        layout.addWidget(self._compress)
        self._metadata = QCheckBox(self.tr("清除文档元数据（标题、作者等）"))
        self._metadata.setObjectName("exportClearMetadata")
        layout.addWidget(self._metadata)
        self._protect: QCheckBox | None = None
        if encrypted:
            self._protect = QCheckBox(self.tr("保留原有密码保护"))
            self._protect.setObjectName("exportKeepEncryption")
            self._protect.setChecked(True)
            layout.addWidget(self._protect)

        buttons = QDialogButtonBox()
        buttons.addButton(self.tr("导出"), QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.tr("取消"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self) -> SaveOptions:
        """Return the current export options."""
        encryption = None
        if self._protect is not None:
            encryption = (
                EncryptionChoice.KEEP if self._protect.isChecked() else EncryptionChoice.REMOVE
            )
        return SaveOptions(
            compress_images=self._compress.isChecked(),
            clear_metadata=self._metadata.isChecked(),
            encryption=encryption,
        )
