from pathlib import Path

import pymupdf
from spikes.run_text_trials import Batch, Sample, modes_for, run_batch


def test_same_covers_every_block_and_real_changes_first_middle_last() -> None:
    for page in range(7):
        for block in range(3):
            modes = modes_for("common", page, 7, block)
            assert modes[0] == "same"
            assert ("mixed" in modes) == (page in (0, 3, 6) and block == 0)
            assert len(modes_for("synthetic", page, 7, block)) == 4


def test_empty_page_has_no_fictitious_paragraphs(tmp_path: Path) -> None:
    path = tmp_path / "empty.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    rows, skipped = run_batch(Batch(Sample(path, "blank", "other"), 0, 1, tmp_path))
    assert not rows
    assert skipped == [{"file_id": "blank", "page": 1, "reason": "无可提取文字段落"}]
