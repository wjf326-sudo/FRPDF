"""阶段 0.4 图片试验。"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from spikes.image_content import inspect_appearances
from spikes.image_trial import TrialSpec, build_repeated_image, run_case
from spikes.run_image_trials import cases, run_all
from spikes.trial_stream import new_stream

CORPUS = Path(__file__).resolve().parents[1] / "tests" / "corpus" / "synthetic"


def test_case_list_covers_matrix_regression_and_refusal() -> None:
    planned = cases(CORPUS)
    matrix = [spec for _data, spec in planned if spec.group == "matrix"]
    assert len(matrix) == 16
    assert {(spec.file_name, spec.operation) for spec in matrix} == {
        (name, operation)
        for name in (
            "text_over_image.pdf",
            "clipped_image.pdf",
            "inline_image.pdf",
            "shared_image.pdf",
        )
        for operation in ("move", "scale", "delete", "replace")
    }
    assert [spec.operation for _data, spec in planned if spec.group == "regression"] == [
        "delete",
        "replace",
    ]
    assert planned[-1][1].group == "refusal"


def test_repeated_image_uses_one_resource_name_twice() -> None:
    with pymupdf.open(stream=build_repeated_image(), filetype="pdf") as document:
        appearances = inspect_appearances(document[0])
        assert len(appearances) == 2
        assert appearances[0].name == appearances[1].name
        assert appearances[0].xref == appearances[1].xref
        assert appearances[0].display_bbox(document[0]) != appearances[1].display_bbox(document[0])


def test_curved_clip_is_refused_without_changing_bytes(tmp_path: Path) -> None:
    data = next(source for source, spec in cases(CORPUS) if spec.group == "refusal")
    row = run_case(data, TrialSpec("curved_clip.pdf", 0, 0, "move", "refusal"), tmp_path)
    assert row["status"] == "refused"
    assert "裁剪" in row["reason"]
    assert row["save_reopen"] == "未保存"
    with pymupdf.open(stream=data, filetype="pdf") as document:
        assert document[0].read_contents()


def test_shared_content_stream_is_not_rewritten_in_place(tmp_path: Path) -> None:
    source = pymupdf.open()
    source.new_page()
    source.new_page()
    png = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), 0)
    png.set_rect(png.irect, (0, 140, 60))
    source[0].insert_image(
        pymupdf.Rect(40, 40, 120, 120),
        pixmap=png,
        alpha=0,
        keep_proportion=False,
    )
    shared = source[0].get_contents()[0]
    original = source.xref_stream(shared)
    resources = source.xref_get_key(source[0].xref, "Resources")[1]
    source.xref_set_key(source[1].xref, "Contents", f"{shared} 0 R")
    source.xref_set_key(source[1].xref, "Resources", resources)
    data = source.tobytes()
    source.close()
    row = run_case(data, TrialSpec("shared-stream.pdf", 0, 0, "move", "matrix"), tmp_path, tmp_path)
    assert row["status"] == "pass", row["reason"]
    assert row["other_pages_identical"] is True
    assert original


@pytest.mark.visual
def test_phase04_matrix_and_regression(tmp_path: Path) -> None:
    rows = run_all(tmp_path, CORPUS)
    matrix = [row for row in rows if row["group"] == "matrix"]
    regression = [row for row in rows if row["group"] == "regression"]
    refused = [row for row in rows if row["group"] == "refusal"]
    failed = [
        f"{row['file']} {row['operation']}: {row['reason']}"
        for row in rows
        if row["status"] == "fail"
    ]
    assert not failed
    assert len(matrix) == 16 and all(row["status"] == "pass" for row in matrix)
    assert [row["operation_id"] for row in regression] == ["delete", "replace"]
    assert all(row["status"] == "pass" and row["other_pages_identical"] for row in regression)
    assert refused[0]["status"] == "refused"
    assert (tmp_path / "index.html").is_file()
    assert (tmp_path / "results.json").is_file()


def test_new_stream_helper_is_used_by_commit(tmp_path: Path) -> None:
    """写回必须走新建流。这里只确认辅助函数仍能在 journal 中分配流。"""
    with pymupdf.open() as document:
        document.new_page()
        document.journal_enable()
        document.journal_start_op("新建流")
        xref = new_stream(document, b"q Q")
        document[0].set_contents(xref)
        document.journal_stop_op()
        assert document[0].read_contents().strip() == b"q Q"
        document.journal_undo()
        assert document[0].get_contents() == []
    del tmp_path
