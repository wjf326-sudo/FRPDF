"""阶段 0.5 撤销试验。"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from spikes.undo_trial import (
    INSERT_LABEL,
    LABELS,
    PAGE_IDS,
    _native_sequence,
    _tobytes_probe,
    build_insert_source,
    build_workbook,
    capture,
    open_bytes,
    run_all,
)


def test_workbook_pages_have_distinct_marks() -> None:
    with open_bytes(build_workbook()) as document:
        view = capture(document)
    assert [page.mark for page in view.pages] == list(PAGE_IDS)
    assert all(
        label in "".join(char for char, _origin, _box in page.text)
        for page, label in zip(view.pages, LABELS, strict=True)
    )
    assert len(set(view.marks)) == 5
    assert view.pages[2].rotation == 0
    assert view.pages[4].cropbox != view.pages[0].cropbox
    with open_bytes(build_insert_source()) as source:
        assert capture(source).marks == (INSERT_LABEL,)


@pytest.mark.visual
def test_phase05_undo_redo_and_snapshot(tmp_path: Path) -> None:
    result = run_all(tmp_path)
    summary = result["summary"]
    assert summary["accepted"], summary["conclusion"]
    assert summary["native_compatible"] == [
        "涂销并写入",
        "移动图片",
        "旋转页面",
        "删除页面",
        "移动页面",
    ]
    assert summary["native_other"] == ["插入页面"]
    assert all(row["status"] == "pass" and row["pixels"] == 0 for row in result["native"]["undo"])
    assert all(row["status"] == "pass" and row["pixels"] == 0 for row in result["native"]["redo"])
    assert result["snapshot"]["accepted"]
    assert result["fault"]["injected"] and result["fault"]["status"] == "pass"
    assert (tmp_path / "index.html").is_file()
    assert (tmp_path / "results.json").is_file()


def test_tobytes_probe_uses_its_own_document() -> None:
    probe = _tobytes_probe(build_workbook())
    assert probe["content_unchanged_by_tobytes"]
    assert probe["position_after_undo"] == [0, 1]
    assert probe["undo_restored_content"] is False
    with pymupdf.open(stream=build_workbook(), filetype="pdf") as document:
        assert document[2].rotation == 0


@pytest.mark.visual
def test_disk_snapshots_preserve_document_information(tmp_path: Path) -> None:
    metadata = {"title": "Undo Test / Document", "author": "Synthetic", "subject": "Snapshot"}
    xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        'pdf:Keywords="full-document snapshot"/>'
        "</rdf:RDF></x:xmpmeta>"
    )
    labels = [{"startpage": 0, "prefix": "Section-", "style": "D", "firstpagenum": 1}]
    attachment = b"Synthetic whole-document test\x00\xff"
    attachment_metadata = {
        "filename": "report.txt",
        "ufilename": "snapshot-report.txt",
        "description": "Snapshot test attachment",
    }
    with open_bytes(build_workbook()) as document:
        document.set_metadata(metadata)
        document.set_xml_metadata(xmp)
        document.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 3]])
        document.set_page_labels(labels)
        document.embfile_add(
            "attachment.txt",
            attachment,
            filename=attachment_metadata["filename"],
            ufilename=attachment_metadata["ufilename"],
            desc=attachment_metadata["description"],
        )
        workbook = document.tobytes()

    result = _native_sequence(workbook, build_insert_source(), tmp_path, tmp_path / "images")
    assert all(row["status"] == "pass" for row in result["undo"] + result["redo"])
    expected_states = (
        ("native-s5.pdf", ("ID4", "ID0", "ID1", "ID2"), 4),
        ("native-s6.pdf", ("ID4", "ID0", INSERT_LABEL, "ID1", "ID2"), 5),
    )
    for name, marks, second_bookmark in expected_states:
        with pymupdf.open(tmp_path / name) as reopened:
            assert capture(reopened).marks == marks
            assert {key: reopened.metadata[key] for key in metadata} == metadata
            assert reopened.get_xml_metadata() == xmp
            assert reopened.get_toc() == [
                [1, "Chapter One", 2],
                [1, "Chapter Two", second_bookmark],
            ]
            assert reopened.get_page_labels() == labels
            assert reopened.embfile_names() == ["attachment.txt"]
            assert reopened.embfile_get("attachment.txt") == attachment
            info = reopened.embfile_info("attachment.txt")
            assert {key: info[key] for key in attachment_metadata} == attachment_metadata


def test_redo_insert_reads_snapshot_from_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redo = pymupdf.Document.journal_redo
    changed = False
    workbook = build_workbook()

    def replace_snapshot_after_native_redo(document: pymupdf.Document) -> None:
        nonlocal changed
        redo(document)
        if document.journal_position()[0] == 5:
            (tmp_path / "native-s6.pdf").write_bytes(workbook)
            changed = True

    monkeypatch.setattr(pymupdf.Document, "journal_redo", replace_snapshot_after_native_redo)
    result = _native_sequence(workbook, build_insert_source(), tmp_path, tmp_path / "images")
    assert changed
    redo_insert = next(row for row in result["redo"] if row["step"] == "重做插入")
    assert redo_insert["status"] == "fail"
    assert redo_insert["actual"] == " | ".join(PAGE_IDS)
