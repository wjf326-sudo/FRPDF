"""Tool-specific fields for the common toolbox dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QWidget,
)

from frpdf.core.tools.compress import CompressSpec
from frpdf.core.tools.extract import ExtractSpec
from frpdf.core.tools.merge import MergeSpec
from frpdf.core.tools.models import Spec
from frpdf.core.tools.rotate import RotateSpec
from frpdf.core.tools.split import SplitSpec
from frpdf.core.tools.to_excel import ExcelSpec
from frpdf.core.tools.to_images import ImagesSpec
from frpdf.core.tools.to_word import WordSpec
from frpdf.ui.preferences import COMPRESSION_PRESETS


class ToolOptions(QWidget):
    """Show the controls needed to make a tool request."""

    output_kind_changed = Signal()

    def __init__(
        self, tool: str, parent: QWidget | None = None, *, compression_preset: str = "recommended"
    ) -> None:
        super().__init__(parent)
        self._tool = tool
        self._form = QFormLayout(self)
        self._form.setContentsMargins(0, 0, 0, 0)
        if tool == "merge":
            self._file_bookmarks = self._check(self.tr("按文件名添加一级书签"))
        elif tool == "extract":
            self._each_page = self._check(self.tr("每页输出一个 PDF"))
            self._each_page.setObjectName("toolEachPage")
            self._each_page.toggled.connect(lambda _: self.output_kind_changed.emit())
        elif tool == "split":
            self._split_fields()
        elif tool == "rotate":
            self._rotate_fields()
        elif tool == "compress":
            self._compress_fields(compression_preset)
        elif tool == "to-images":
            self._image_fields()
        elif tool == "to-word":
            self._word_fields()
        elif tool == "to-excel":
            self._excel_fields()
        else:
            raise ValueError(f"未知工具：{tool}")

    @property
    def per_file_ranges(self) -> bool:
        """Whether users can specify a different page range for each input."""
        return self._tool in ("merge", "extract", "to-images", "to-word", "to-excel")

    def directory_output(self, input_count: int) -> bool:
        """Whether the current options need a newly named output directory."""
        if self._tool == "extract":
            return self._each_page.isChecked()
        return self._tool in ("split", "to-images") or (
            self._tool in ("rotate", "compress", "to-word", "to-excel") and input_count > 1
        )

    @property
    def output_suffix(self) -> str:
        """Return the selected single-file suffix for output prompts."""
        if self._tool == "to-images":
            return f".{self._format.currentData()}"
        return {"to-word": ".docx", "to-excel": ".xlsx"}.get(self._tool, ".pdf")

    def _check(self, title: str) -> QCheckBox:
        widget = QCheckBox(title)
        self._form.addRow(widget)
        return widget

    def _combo(self, label: str, items: tuple[tuple[str, str | int], ...]) -> QComboBox:
        widget = QComboBox()
        for title, value in items:
            widget.addItem(title, value)
        self._form.addRow(label, widget)
        return widget

    def _number(self, label: str, low: int, high: int, value: int) -> QSpinBox:
        widget = QSpinBox()
        widget.setRange(low, high)
        widget.setValue(value)
        self._form.addRow(label, widget)
        return widget

    def _range_field(self, example: str) -> QLineEdit:
        widget = QLineEdit()
        widget.setPlaceholderText(example)
        self._form.addRow(self.tr("页码范围"), widget)
        return widget

    def _split_fields(self) -> None:
        self._split_mode = self._combo(
            self.tr("拆分方式"),
            (
                (self.tr("固定页数"), "fixed"),
                (self.tr("自定义区间"), "ranges"),
                (self.tr("一级书签"), "bookmarks"),
                (self.tr("每页一个文件"), "each"),
            ),
        )
        self._pages_per_file = self._number(self.tr("每份页数"), 1, 2_147_483_647, 1)
        self._range = self._range_field(self.tr("例如 1-3,5,8-"))
        self._split_mode.currentIndexChanged.connect(self._update_split)
        self._update_split(0)

    def _update_split(self, index: int) -> None:
        self._pages_per_file.setEnabled(index == 0)
        self._range.setEnabled(index == 1)

    def _rotate_fields(self) -> None:
        self._angle = self._combo(
            self.tr("顺时针角度"), (("90°", 90), ("180°", 180), ("270°", 270))
        )
        self._rotate_mode = self._combo(
            self.tr("旋转范围"),
            (
                (self.tr("全部页"), "all"),
                (self.tr("奇数页"), "odd"),
                (self.tr("偶数页"), "even"),
                (self.tr("指定页码"), "ranges"),
            ),
        )
        self._range = self._range_field(self.tr("例如 1-3,5"))
        self._rotate_mode.currentIndexChanged.connect(
            lambda index: self._range.setEnabled(index == 3)
        )
        self._range.setEnabled(False)

    def _compress_fields(self, preset: str) -> None:
        self._preset = self._combo(
            self.tr("压缩预设"),
            (
                (self.tr("推荐"), "recommended"),
                (self.tr("无损"), "lossless"),
                (self.tr("强力"), "strong"),
                (self.tr("自定义"), "custom"),
            ),
        )
        self._preset.setObjectName("toolCompressionPreset")
        self._threshold = self._number(self.tr("处理高于此 DPI 的图片"), 1, 2_147_483_647, 150)
        self._target_dpi = self._number(self.tr("目标 DPI"), 1, 2_147_483_647, 150)
        self._quality = self._number(self.tr("JPEG 质量"), 1, 100, 75)
        self._metadata = self._check(self.tr("清除元数据"))
        self._thumbnails = self._check(self.tr("清除 PDF 内嵌缩略图"))
        self._attachments = self._check(self.tr("清除附件"))
        self._javascript = self._check(self.tr("清除 JavaScript"))
        self._gray = self._check(self.tr("转为灰度"))
        if preset in COMPRESSION_PRESETS:
            self._preset.setCurrentIndex(self._preset.findData(preset))
        self._preset.currentIndexChanged.connect(self._update_compress)
        self._update_compress()

    def _update_compress(self) -> None:
        custom = self._preset.currentData() == "custom"
        for widget in (self._threshold, self._target_dpi, self._quality):
            widget.setEnabled(custom)

    def _image_fields(self) -> None:
        self._layout = self._combo(
            self.tr("输出方式"),
            (
                (self.tr("逐页图片"), "pages"),
                (self.tr("多页 TIFF"), "multipage"),
                (self.tr("纵向长图"), "long"),
                (self.tr("提取原始图片"), "embedded"),
            ),
        )
        self._format = self._combo(
            self.tr("格式"), (("PNG", "png"), ("JPG", "jpg"), ("TIFF", "tiff"))
        )
        self._dpi = self._number(self.tr("DPI"), 72, 600, 144)
        self._layout.currentIndexChanged.connect(self._update_images)
        self._format.currentIndexChanged.connect(lambda _: self.output_kind_changed.emit())

    def _update_images(self, index: int) -> None:
        self._format.setEnabled(index not in (1, 3))
        self._dpi.setEnabled(index != 3)
        if index == 1:
            self._format.setCurrentIndex(2)
        self.output_kind_changed.emit()

    def _word_fields(self) -> None:
        guidance = QLabel(
            self.tr(
                "无文字层的扫描件需先做 OCR。复杂版面和旋转文字可能无法完整还原。"
                "部分矢量图和旋转图片需要 OpenCV。"
            )
        )
        guidance.setObjectName("toolWordGuidance")
        guidance.setWordWrap(True)
        self._form.addRow(guidance)

    def _excel_fields(self) -> None:
        self._borderless = self._check(self.tr("识别无框线表格（实验）"))
        self._borderless.setObjectName("toolExcelBorderless")
        self._single_sheet = self._check(self.tr("把结果合并到一个工作表"))
        self._single_sheet.setObjectName("toolExcelSingleSheet")
        self._text_fallback = self._check(self.tr("没有表格时按文本行导出"))
        self._text_fallback.setObjectName("toolExcelTextFallback")

    def spec(
        self,
        inputs: tuple[Path, ...],
        output: Path,
        ranges: tuple[str | None, ...] = (),
        passwords: tuple[str | None, ...] = (),
        overwrite: bool = False,
    ) -> Spec:
        """Build the same request type that the CLI sends to the subprocess."""
        common = dict(inputs=inputs, output=output, passwords=passwords, overwrite=overwrite)
        if self._tool == "merge":
            return MergeSpec(
                **common, page_ranges=ranges, file_bookmarks=self._file_bookmarks.isChecked()
            )
        if self._tool == "extract":
            return ExtractSpec(**common, page_ranges=ranges, each_page=self._each_page.isChecked())
        if self._tool == "split":
            mode = self._split_mode.currentData()
            return SplitSpec(
                **common,
                pages_per_file=self._pages_per_file.value() if mode == "fixed" else None,
                ranges=self._range.text() if mode == "ranges" else None,
                by_bookmarks=mode == "bookmarks",
                each_page=mode == "each",
            )
        if self._tool == "rotate":
            mode = self._rotate_mode.currentData()
            return RotateSpec(
                **common,
                angle=self._angle.currentData(),
                selection="all" if mode == "ranges" else mode,
                page_range=self._range.text() if mode == "ranges" else None,
            )
        if self._tool == "compress":
            preset = self._preset.currentData()
            custom = preset == "custom"
            return CompressSpec(
                **common,
                preset=preset,
                dpi_threshold=self._threshold.value() if custom else None,
                dpi_target=self._target_dpi.value() if custom else None,
                quality=self._quality.value() if custom else None,
                scrub_metadata=self._metadata.isChecked(),
                scrub_thumbnails=self._thumbnails.isChecked(),
                scrub_attachments=self._attachments.isChecked(),
                scrub_javascript=self._javascript.isChecked(),
                grayscale=self._gray.isChecked(),
            )
        if self._tool == "to-word":
            return WordSpec(**common, page_ranges=ranges)
        if self._tool == "to-excel":
            return ExcelSpec(
                **common,
                page_ranges=ranges,
                borderless=self._borderless.isChecked(),
                single_sheet=self._single_sheet.isChecked(),
                text_fallback=self._text_fallback.isChecked(),
            )
        return ImagesSpec(
            **common,
            dpi=self._dpi.value(),
            image_format=self._format.currentData(),
            layout=self._layout.currentData(),
            page_ranges=ranges,
        )
