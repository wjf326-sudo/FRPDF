"""Verify the Word and rendering smoke against the shared synthetic sample."""

from pathlib import Path

import pytest
from spikes.run_package_smoke import run_smoke

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.visual
def test_source_smoke_converts_only_first_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("docx")
    pytest.importorskip("numpy")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    source = ROOT / "tests/corpus/synthetic/shared_image.pdf"
    result = run_smoke(source, tmp_path)
    assert result["passed"]
    assert result["source_pages"] == 2
    assert result["converted_page"] == 1
    assert result["converter"].startswith("frpdf.vendor.pdf2docx.")
    assert result["docx_images"] >= 1
    assert result["qt_platform"] == "offscreen"
    for name in ("first-page.png", "first-page.docx", "results.json"):
        assert (tmp_path / name).is_file()
