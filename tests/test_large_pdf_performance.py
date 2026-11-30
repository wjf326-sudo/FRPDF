"""Run the large-document Windows benchmark from opt-in nightly jobs."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.slow
@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("FRPDF_RUN_PERF") != "1",
    reason="run Windows large-document benchmark with FRPDF_RUN_PERF=1",
)
def test_large_document_benchmark(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/benchmark_large_pdf.py"),
            "--output",
            str(tmp_path),
            "--label",
            "nightly",
        ],
        cwd=ROOT,
        check=True,
        timeout=630,
    )
    result = json.loads((tmp_path / "benchmark-nightly.json").read_text(encoding="utf-8"))
    (text,) = result["fixtures"]["text"]["runs"]
    (raster,) = result["fixtures"]["raster"]["runs"]
    assert text["pages"] == 1000 and text["phases"]["search_all_pages"]["matches"] == 91
    assert raster["pages"] == 128 and raster["phases"]["search_all_pages"]["matches"] == 0
    assert raster["fixture_bytes"] >= 128 * 1140 * 1140 * 3
    assert text["source_unchanged"] and raster["source_unchanged"]
    assert text["phases"]["first_text_draft_paint"]["opened"]
