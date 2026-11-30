"""Exercise PDF-to-Word conversion through the spawned tool and CLI."""

from __future__ import annotations

import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep

import pymupdf
from docx import Document
from PIL import Image

from frpdf.core.tools.to_word import WordSpec, run
from frpdf.core.tools.worker import ToolTask


def _word(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "to-word", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def _source(path: Path, *texts: str, permissions: int | None = None) -> None:
    path.parent.mkdir(exist_ok=True)
    with pymupdf.open() as pdf:
        for text in texts:
            page = pdf.new_page(width=340, height=420)
            if text:
                page.insert_text((36, 55), text)
            else:
                data = BytesIO()
                Image.new("RGB", (48, 48), (40, 78, 120)).save(data, format="PNG")
                page.insert_image(pymupdf.Rect(20, 20, 320, 400), stream=data.getvalue())

        if permissions is None:
            pdf.save(path)
        else:
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="owner-test-credential",
                user_pw="reader-test-credential",
                permissions=permissions,
            )


def _paragraphs(path: Path) -> list[str]:
    return [p.text for p in Document(path).paragraphs if p.text.strip()]


def test_word_cli_converts_selected_pages_and_reports_progress(tmp_path: Path) -> None:
    source, output = tmp_path / "中文源 β.pdf", tmp_path / "转换结果.docx"
    _source(source, "First selected page", "Page to omit", "Last selected page")
    original = source.read_bytes()

    result = _word(source, "-o", output, "--pages", "1,3")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    assert "正在解析 PDF 第 1 页" in result.stderr
    assert "正在解析 PDF 第 3 页" in result.stderr
    assert "正在写入 PDF 第 3 页" in result.stderr
    assert "PDF 第 2 页" not in result.stderr
    assert _paragraphs(output) == ["First selected page", "Last selected page"]
    assert source.read_bytes() == original


def test_word_scan_preflight_rejects_scan_only_and_warns_for_mixed(tmp_path: Path) -> None:
    source, output = tmp_path / "扫描混合.pdf", tmp_path / "扫描混合.docx"
    _source(source, "Editable text on page one", "")
    output.write_bytes(b"existing output")

    scan = _word(source, "-o", output, "--pages", "2", "--overwrite")

    assert scan.returncode == 1, scan.stderr
    assert "扫描件暂不支持 OCR" in scan.stderr
    assert "正在分析文档版面" not in scan.stderr
    assert output.read_bytes() == b"existing output"
    assert not list(tmp_path.glob(".frpdf-*"))

    mixed = _word(source, "-o", output, "--overwrite")

    assert mixed.returncode == 0, mixed.stderr
    assert mixed.stderr.index("第 2 页没有可转换的可见文字") < mixed.stderr.index(
        "正在分析文档版面"
    )
    assert mixed.stderr.count("可能是扫描页") == 2
    assert _paragraphs(output) == ["Editable text on page one"]
    assert len(Document(output).inline_shapes) == 1


def test_word_never_publishes_an_empty_rotated_text_conversion(tmp_path: Path) -> None:
    source, output = tmp_path / "旋转文字.pdf", tmp_path / "旋转文字.docx"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=340, height=420)
        page.insert_text((36, 55), "Readable rotated text")
        page.set_rotation(90)
        pdf.save(source)

    result = _word(source, "-o", output)

    if result.returncode == 0:
        assert _paragraphs(output) == ["Readable rotated text"]
    else:
        assert result.returncode == 1
        assert "转换结果没有可编辑文字" in result.stderr
        assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_word_batch_disambiguates_stems_and_checks_copy_permission(tmp_path: Path) -> None:
    first = tmp_path / "a" / "同名.pdf"
    second = tmp_path / "b" / "同名.pdf"
    output = tmp_path / "批量输出"
    _source(first, "Discard first", "Keep first")
    _source(second, "Keep encrypted second", permissions=pymupdf.PDF_PERM_COPY)
    original = (first.read_bytes(), second.read_bytes())
    password_file = tmp_path / "密码.txt"
    password_file.write_text("reader-test-credential\n", encoding="utf-8")

    result = _word(
        first, second, "-o", output, "--pages", "1=2", "--password-file", f"2={password_file}"
    )

    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert [path.name for path in paths] == ["同名.docx", "同名_2.docx"]
    assert [_paragraphs(path) for path in paths] == [["Keep first"], ["Keep encrypted second"]]
    assert (first.read_bytes(), second.read_bytes()) == original

    protected = tmp_path / "禁止复制.pdf"
    denied_output = tmp_path / "未生成批次"
    _source(protected, "Do not export", permissions=0)
    password_file.write_text("owner-test-credential\n", encoding="utf-8")

    denied = _word(first, protected, "-o", denied_output, "--password-file", f"2={password_file}")

    assert denied.returncode == 1, denied.stderr
    assert protected.name in denied.stderr and "复制" in denied.stderr
    assert "owner-test-credential" not in denied.stderr
    assert not denied_output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_cancel_during_word_page_parsing_preserves_output(tmp_path: Path) -> None:
    source, output = tmp_path / "many.pdf", tmp_path / "cancel.docx"
    _source(source, *(f"Conversion page {page}" for page in range(80)))
    output.write_bytes(b"existing output")
    spec = WordSpec(inputs=(source,), output=output, overwrite=True)
    deadline = monotonic() + 20
    started = False

    with ToolTask(run, spec) as task:
        while not task.finished and monotonic() < deadline:
            updates = task.poll()
            if not started and any("正在解析 PDF 第" in update.message for update in updates):
                started = True
                task.cancel()
            sleep(0.01)
        assert started
        assert task.finished and task.cancelled and task.error is None

    assert output.read_bytes() == b"existing output"
    assert not list(tmp_path.glob(".frpdf-*"))
