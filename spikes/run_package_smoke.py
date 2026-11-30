"""Open, render and convert the first page of a PDF in phase 0.7."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import multiprocessing
import os
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf

logger = logging.getLogger(__name__)
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _comparable(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _word_contents(path: Path) -> tuple[str, int]:
    with ZipFile(path) as package:
        damaged = package.testzip()
        if damaged is not None:
            raise ValueError(f"DOCX 成员损坏：{damaged}")
        root = ElementTree.fromstring(package.read("word/document.xml"))
        if root.find(f"{WORD_NS}body") is None:
            raise ValueError("DOCX 缺少文档正文")
        text = "".join(node.text or "" for node in root.iter(f"{WORD_NS}t"))
        image_count = sum(name.startswith("word/media/") for name in package.namelist())
    return text, image_count


def run_smoke(input_path: Path, output_dir: Path) -> dict[str, Any]:
    """运行 PDF 到 PNG 和单页 DOCX 的真实本机运行链路。"""
    from PySide6 import __version__ as pyside_version
    from PySide6.QtCore import QByteArray, qVersion
    from PySide6.QtGui import QImage, QPixmap
    from PySide6.QtWidgets import QApplication, QGraphicsScene

    from frpdf.vendor.pdf2docx import Converter

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    data = input_path.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as source:
        first_page = source[0]
        source_pages = source.page_count
        first_text = _comparable(first_page.get_text())
        second_text = _comparable(source[1].get_text()) if source_pages > 1 else ""
        source_has_image = bool(first_page.get_image_info())
        pixels = first_page.get_pixmap(dpi=96, colorspace=pymupdf.csRGB, alpha=False)
        png = pixels.tobytes("png")
        expected_size = (pixels.width, pixels.height)
    if not first_text:
        raise ValueError("冒烟样本的首页须有可提取文字")
    samples = pixels.samples_mv
    if min(samples) == max(samples):
        raise ValueError("首页图像没有可见内容")

    image = QImage.fromData(QByteArray(png), "PNG")
    scene = QGraphicsScene()
    preview = scene.addPixmap(QPixmap.fromImage(image))
    qt_size = (preview.pixmap().width(), preview.pixmap().height())
    if image.isNull() or qt_size != expected_size:
        raise ValueError(f"Qt 未能显示完整的页面图像：{qt_size}")

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="word-smoke-", dir=output_dir) as directory:
        working_word = Path(directory) / "first-page.docx"
        converter = Converter(stream=data)
        try:
            converter.convert(str(working_word), start=0, end=1, multi_processing=False)
        finally:
            converter.close()
        word_text, word_images = _word_contents(working_word)
        if first_text not in _comparable(word_text):
            raise ValueError("重开 DOCX 后找不到 PDF 首页的完整样本文字")
        if second_text and second_text not in first_text and second_text in _comparable(word_text):
            raise ValueError("单页转换的 DOCX 含第二页文字")
        if source_has_image and not word_images:
            raise ValueError("转换后的 DOCX 缺少首页图片")
        word_size = working_word.stat().st_size
        working_word.replace(output_dir / "first-page.docx")

    (output_dir / "first-page.png").write_bytes(png)
    result = {
        "passed": True,
        "frozen": bool(getattr(sys, "frozen", False)),
        "python": sys.version.split()[0],
        "pymupdf": pymupdf.VersionBind,
        "mupdf": pymupdf.VersionFitz,
        "qt": qVersion(),
        "pyside": pyside_version,
        "qt_platform": app.platformName(),
        "converter": Converter.__module__,
        "input_sha256": hashlib.sha256(data).hexdigest(),
        "source_pages": source_pages,
        "converted_page": 1,
        "image_size": expected_size,
        "render_sha256": hashlib.sha256(png).hexdigest(),
        "docx_text": word_text,
        "docx_images": word_images,
        "docx_bytes": word_size,
    }
    report_path = output_dir / "results.json"
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    """运行命令行冒烟入口并返回真实结果。"""
    parser = argparse.ArgumentParser(description="阶段 0.7 PDF、渲染和单页 Word 转换冒烟")
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run_smoke(args.input, args.out)
    except Exception:
        logger.exception("阶段 0.7 冒烟失败")
        return 1
    logger.info("冒烟通过，报告：%s", args.out / "results.json")
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
