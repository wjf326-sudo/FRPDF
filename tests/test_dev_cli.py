"""Exercise text edits using the public Python command line."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf

CORPUS = Path(__file__).resolve().parent / "corpus" / "synthetic"


def _invoke(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "dev", "edit-text", *args],
        env=dict(os.environ, PYTHONUTF8="1", LOCALAPPDATA=str(tmp_path / "local-data")),
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=75,
    )


def test_dev_edit_text_selects_block_rechecks_saved_pdf_and_reports(tmp_path: Path) -> None:
    source = CORPUS / "zh_en_mixed.pdf"
    original = source.read_bytes()
    listing = _invoke(tmp_path, str(source), "--page", "1", "--list-blocks")
    assert listing.returncode == 0, listing.stderr
    assert "1 [1.1] 可编辑 中英混排\xa0Mixed Latin 2026" in listing.stdout
    output = tmp_path / "改字结果.pdf"
    response = _invoke(
        tmp_path,
        str(source),
        "--page",
        "1",
        "--block",
        "1.1",
        "--text",
        "验证中文段落",
        "-o",
        str(output),
        "--report",
    )
    assert response.returncode == 0, response.stderr
    assert response.stdout.splitlines() == [str(output)]
    with pymupdf.open(output) as pdf:
        assert pdf[0].get_text().strip() == "验证中文段落"
        assert not pdf.is_repaired
    report = output.with_name("改字结果-report")
    assert (report / "index.html").is_file()
    (result,) = json.loads((report / "results.json").read_text(encoding="utf-8"))["cases"]
    assert result["inside_changed"] > 0 and result["outside_changed"] == 0
    assert source.read_bytes() == original


def test_dev_listing_rejects_overwrite_flag(tmp_path: Path) -> None:
    result = _invoke(
        tmp_path, str(CORPUS / "subset_font.pdf"), "--page", "1", "--list-blocks", "--overwrite"
    )
    assert result.returncode == 2
    assert "仅接受" in result.stderr


def test_dev_edit_rejects_rotated_content_and_preserves_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "existing.pdf"
    output.write_bytes(b"existing output")
    rotated = CORPUS / "rotated_90.pdf"
    response = _invoke(
        tmp_path,
        str(rotated),
        "--page",
        "1",
        "--block",
        "1",
        "--text",
        "禁止改字",
        "-o",
        str(output),
        "--overwrite",
        "--report",
    )
    assert response.returncode == 1
    assert "旋转" in response.stderr
    assert output.read_bytes() == b"existing output"
    assert not output.with_name("existing-report").exists()
    assert not list(tmp_path.glob(".frpdf-edit-*"))


def test_dev_edit_rejects_output_alias_and_invalid_index(tmp_path: Path) -> None:
    source = tmp_path / "original.pdf"
    original = (CORPUS / "subset_font.pdf").read_bytes()
    source.write_bytes(original)
    response = _invoke(
        tmp_path,
        str(source),
        "--page",
        "1",
        "--block",
        "1",
        "--text",
        "",
        "-o",
        str(source),
        "--overwrite",
    )
    assert response.returncode == 1
    assert "不能覆盖输入" in response.stderr and source.read_bytes() == original
    output = tmp_path / "missing.pdf"
    response = _invoke(
        tmp_path,
        str(source),
        "--page",
        "1",
        "--block",
        "1000",
        "--text",
        "",
        "-o",
        str(output),
    )
    assert response.returncode == 1 and "--list-blocks" in response.stderr
    assert not output.exists()


def test_dev_help_runs_without_importing_qt() -> None:
    response = subprocess.run(
        [
            sys.executable,
            "-c",
            "from frpdf.__main__ import main\n"
            "import sys\n"
            "try:\n    main(['dev', 'edit-text', '--help'])\n"
            "except SystemExit as exc:\n    assert exc.code == 0\n"
            "assert not any(key.startswith('PySide6') for key in sys.modules)\n",
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert response.returncode == 0, response.stderr.decode("utf-8", errors="replace")
