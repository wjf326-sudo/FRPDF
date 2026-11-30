"""Application version, source links and locally shipped licenses."""

from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from frpdf.release_info import https_url, read_license_text, release_info
from frpdf.resources import resource_file


class AboutDialog(QDialog):
    """Show the version and both legal documents without leaving the application."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aboutDialog")
        self.setWindowTitle(self.tr("关于 FRPDF"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(620, 480)
        info = release_info()
        layout = QVBoxLayout(self)

        header = QHBoxLayout()
        if (icon := resource_file("icons/frpdf.png")) is not None:
            image = QLabel()
            image.setPixmap(QIcon(str(icon)).pixmap(QSize(48, 48), self.devicePixelRatioF()))
            header.addWidget(image)
        identity = QVBoxLayout()
        name = QLabel("FRPDF")
        title_font = name.font()
        title_font.setBold(True)
        title_font.setPointSizeF(1.4 * title_font.pointSizeF())
        name.setFont(title_font)
        identity.addWidget(name)
        version = QLabel(self.tr("版本 {version}").format(version=info.version))
        version.setObjectName("aboutVersion")
        version.setTextFormat(Qt.TextFormat.PlainText)
        version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.addWidget(version)
        header.addLayout(identity, 1)
        layout.addLayout(header)
        layout.addWidget(QLabel(self.tr("采用 GNU AGPL-3.0 开源许可证")))

        source = QLabel(self.tr("公开源码地址尚未配置"))
        source.setObjectName("sourceRepository")
        source.setWordWrap(True)
        if (link := https_url(info.source_url or "")) is not None:
            safe = escape(link, quote=True)
            source.setText(self.tr('源码地址：<a href="{url}">{url}</a>').format(url=safe))
            source.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            source.linkActivated.connect(self._open_link)
        layout.addWidget(source)
        if info.source_directory is not None:
            self._source_directory = info.source_directory
            local = QPushButton(self.tr("打开本地源码目录"))
            local.setObjectName("openLocalSource")
            local.clicked.connect(self._open_local_source)
            layout.addWidget(local, alignment=Qt.AlignmentFlag.AlignLeft)

        tabs = QTabWidget()
        tabs.setObjectName("aboutLicenseTabs")
        notices = QTextBrowser()
        notices.setObjectName("thirdPartyLicenses")
        notices.setOpenLinks(False)
        notices.anchorClicked.connect(self._open_notice_link)
        if (document := read_license_text("THIRD_PARTY_NOTICES.md")) is not None:
            notices.setMarkdown(document)
        else:
            notices.setPlainText(self.tr("找不到随程序提供的第三方许可声明。"))
        tabs.addTab(notices, self.tr("第三方许可"))

        legal = QPlainTextEdit()
        legal.setObjectName("projectLicense")
        legal.setReadOnly(True)
        legal.setPlainText(
            read_license_text("LICENSE") or self.tr("找不到随程序提供的 AGPL-3.0 许可证全文。")
        )
        tabs.addTab(legal, self.tr("FRPDF 许可证"))
        layout.addWidget(tabs, 1)

        buttons = QDialogButtonBox()
        close = buttons.addButton(self.tr("关闭"), QDialogButtonBox.ButtonRole.RejectRole)
        close.setObjectName("closeAbout")
        close.setDefault(True)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _open_local_source(self) -> None:
        directory: Path = self._source_directory
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _open_notice_link(self, url: QUrl) -> None:
        self._open_link(url.toString(QUrl.ComponentFormattingOption.FullyEncoded))

    def _open_link(self, link: str) -> None:
        if (target := https_url(link)) is not None:
            QDesktopServices.openUrl(QUrl(target))
