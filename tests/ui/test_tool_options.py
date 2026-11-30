"""Tool option widgets construct the requests used by the worker."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QComboBox, QSpinBox
from pytestqt.qtbot import QtBot

from frpdf.core.tools.compress import CompressSpec
from frpdf.core.tools.extract import ExtractSpec
from frpdf.core.tools.to_images import ImagesSpec
from frpdf.ui.tool_options import ToolOptions


def test_extract_switches_between_file_and_directory(qtbot: QtBot, tmp_path: Path) -> None:
    options = ToolOptions("extract")
    qtbot.addWidget(options)
    assert options.per_file_ranges and not options.directory_output(2)
    each_page = options.findChild(QCheckBox, "toolEachPage")
    assert each_page is not None
    with qtbot.waitSignal(options.output_kind_changed):
        each_page.setChecked(True)
    assert options.directory_output(2)
    inputs = (tmp_path / "one.pdf", tmp_path / "two.pdf")
    output = tmp_path / "批量输出"
    assert options.spec(inputs, output, ("2-", "1"), (None, "synthetic")) == ExtractSpec(
        inputs=inputs,
        output=output,
        page_ranges=("2-", "1"),
        passwords=(None, "synthetic"),
        each_page=True,
    )


def test_multipage_images_enforce_tiff(qtbot: QtBot, tmp_path: Path) -> None:
    options = ToolOptions("to-images")
    qtbot.addWidget(options)
    modes, formats = options.findChildren(QComboBox)
    modes.setCurrentIndex(modes.findData("multipage"))
    assert formats.currentData() == "tiff" and not formats.isEnabled()
    output = tmp_path / "images"
    result = options.spec((tmp_path / "sample.pdf",), output)
    assert isinstance(result, ImagesSpec) and result.output == output
    assert result.layout == "multipage" and result.image_format == "tiff"


@pytest.mark.parametrize(
    ("preference", "expected"),
    [
        ("lossless", "lossless"),
        ("strong", "strong"),
        ("recommended", "recommended"),
        ("custom", "recommended"),
    ],
)
def test_compression_default_only_seeds_one_run(
    qtbot: QtBot, tmp_path: Path, preference: str, expected: str
) -> None:
    options = ToolOptions("compress", compression_preset=preference)
    qtbot.addWidget(options)
    preset = options.findChild(QComboBox, "toolCompressionPreset")
    assert preset is not None and preset.currentData() == expected
    threshold, target, quality = options.findChildren(QSpinBox)
    assert not any(field.isEnabled() for field in (threshold, target, quality))
    inputs, output = (tmp_path / "source.pdf",), tmp_path / "compressed.pdf"
    assert options.spec(inputs, output, ("",), (None,)) == CompressSpec(
        inputs=inputs, output=output, passwords=(None,), preset=expected
    )

    preset.setCurrentIndex(preset.findData("custom"))
    assert all(field.isEnabled() for field in (threshold, target, quality))
    threshold.setValue(180)
    target.setValue(120)
    quality.setValue(65)
    assert options.spec(inputs, output, ("",), (None,)) == CompressSpec(
        inputs=inputs,
        output=output,
        passwords=(None,),
        preset="custom",
        dpi_threshold=180,
        dpi_target=120,
        quality=65,
    )
