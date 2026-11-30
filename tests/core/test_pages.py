"""Verify ordered page actions and complete, durable snapshot boundaries."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pikepdf
import pymupdf
import pytest

from frpdf.core import pages, snapshots
from frpdf.core.document import PdfDocument, PdfHistoryError, PdfReadOnlyError
from frpdf.core.export import export_pdf


def _document(title: str = "Local", *, permissions: int | None = None, count: int = 5) -> bytes:
    with pymupdf.open() as pdf:
        for index in range(count):
            page = pdf.new_page(width=220 + 10 * index, height=300)
            page.insert_text((24, 48), f"{title} page {index + 1}")
        pdf.set_metadata({"title": title, "author": "FRPDF"})
        pdf.set_xml_metadata(f"<frpdf>{title}</frpdf>")
        pdf.set_toc([[1, "First", 1], [1, "Last", count]])
        bookmark = pdf.get_toc(simple=False)[1][3]
        bookmark.update(color=(1, 0, 0), bold=True, italic=True)
        pdf.set_toc_item(1, dest_dict=bookmark)
        pdf.set_page_labels(
            [{"startpage": 0, "prefix": f"{title}-", "style": "D", "firstpagenum": 4}]
        )
        pdf.embfile_add("example.txt", f"{title} bytes".encode(), desc="Fixture attachment")
        pdf.xref_set_key(pdf.pdf_catalog(), "PageMode", "/UseOutlines")
        if permissions is None:
            mu = pymupdf.mupdf
            data = mu.fz_new_buffer(1024)
            output = mu.FzOutput(data)
            mu.pdf_write_document(
                mu.pdf_document_from_fz_document(pdf.this), output, mu.PdfWriteOptions()
            )
            output.fz_close_output()
            return bytes(mu.fz_buffer_storage_memoryview(data))
        return pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw="reader",
            owner_pw="owner",
            permissions=permissions,
        )


def _labels(pdf: pymupdf.Document) -> list[str]:
    return [page.get_label() for page in pdf]


def _text(pdf: pymupdf.Document) -> list[str]:
    return [
        pymupdf.TextPage(page.get_displaylist().get_textpage()).extractText().strip()
        for page in pdf
    ]


def _render(document: PdfDocument) -> list[tuple[float, float, bytes]]:
    return [
        (*document.page_size(i), document.render(i, 1).samples) for i in range(document.page_count)
    ]


def test_rotate_delete_and_move_preserve_page_order_labels_and_bookmarks() -> None:
    with PdfDocument.from_bytes(_document()) as doc:
        starting = _render(doc)
        assert pages.rotate(doc, [3, 1, 3], 90)
        assert [page.rotation for page in doc._pdf] == [0, 90, 0, 90, 0]
        assert pages.move(doc, [4, 1], 0)
        assert _text(doc._pdf) == [f"Local page {index}" for index in (2, 5, 1, 3, 4)]
        assert _labels(doc._pdf) == [f"Local-{index}" for index in (5, 8, 4, 6, 7)]
        toc = doc._pdf.get_toc(simple=False)
        assert [item[2] for item in toc] == [3, 2]
        assert toc[1][3]["bold"] and toc[1][3]["italic"]
        assert toc[1][3]["color"] == (1, 0, 0)
        assert pages.delete(doc, [0, 2])
        assert _text(doc._pdf) == [f"Local page {index}" for index in (5, 3, 4)]
        assert _labels(doc._pdf) == [f"Local-{index}" for index in (8, 6, 7)]
        assert doc._pdf.get_toc()[-1] == [1, "Last", 1]
        ending = _render(doc)
        reopened_labels = _labels(doc._pdf)
        assert doc.undo() and doc.undo() and doc.undo() and not doc.can_undo
        assert _render(doc) == starting and _labels(doc._pdf) == [f"Local-{i}" for i in range(4, 9)]
        assert doc.redo() and doc.redo() and doc.redo() and not doc.can_redo
        assert _render(doc) == ending and _labels(doc._pdf) == reopened_labels


@pytest.mark.parametrize(
    ("selection", "boundary", "expected"),
    [([0, 1], 5, [3, 4, 5, 1, 2]), ([3, 1], 3, [1, 3, 2, 4, 5]), ([2, 4], 2, [1, 2, 3, 5, 4])],
)
def test_move_accepts_original_boundaries_and_preserves_selection_order(
    selection: list[int], boundary: int, expected: list[int]
) -> None:
    with PdfDocument.from_bytes(_document()) as doc:
        assert pages.move(doc, selection, boundary)
        assert _text(doc._pdf) == [f"Local page {index}" for index in expected]
        assert doc.undo() and doc.redo()


def test_last_page_guard_noops_and_invalid_parameters_do_not_change_history() -> None:
    with PdfDocument.from_bytes(_document(count=1)) as doc:
        assert not pages.rotate(doc, [0], 360)
        assert not pages.move(doc, [0], 1)
        assert not pages.delete(doc, [])
        with pytest.raises(ValueError, match="至少"):
            pages.delete(doc, [0])
        with pytest.raises(IndexError):
            pages.rotate(doc, [-1], 90)
        with pytest.raises(ValueError):
            pages.rotate(doc, [0], 15)
        with pytest.raises(IndexError):
            pages.insert_blank(doc, 2, 220, 320)
        with pytest.raises(ValueError):
            pages.insert_blank(doc, 0, float("inf"), 320)
        assert doc.page_count == 1 and not doc.is_dirty and not doc.can_undo


def test_both_snapshot_insert_kinds_preserve_catalog_and_the_surrounding_native_steps() -> None:
    with (
        PdfDocument.from_bytes(_document()) as doc,
        PdfDocument.from_bytes(_document("Imported")) as incoming,
    ):
        stages = [_render(doc)]
        assert pages.rotate(doc, [0], 180)
        stages.append(_render(doc))
        assert pages.insert_blank(doc, 1, 190, 275)
        stages.append(_render(doc))
        assert doc.page_size(1) == (190, 275)
        assert pages.insert_from(doc, incoming, 2, [4, 1])
        stages.append(_render(doc))
        assert _text(doc._pdf)[:5] == [
            "Local page 1",
            "",
            "Imported page 2",
            "Imported page 5",
            "Local page 2",
        ]
        assert _labels(doc._pdf)[:5] == ["Local-4", "2", "Imported-5", "Imported-8", "Local-5"]
        assert doc._pdf.metadata["title"] == "Local"
        assert doc._pdf.get_xml_metadata() == "<frpdf>Local</frpdf>"
        assert doc._pdf.embfile_get("example.txt") == b"Local bytes"
        assert doc._pdf.get_toc() == [[1, "First", 1], [1, "Last", 8]]
        assert doc._pdf.xref_get_key(doc._pdf.pdf_catalog(), "PageMode") == ("name", "/UseOutlines")
        assert _labels(incoming._pdf) == [f"Imported-{i}" for i in range(4, 9)]
        assert pages.rotate(doc, [2, 7], -90)
        stages.append(_render(doc))

        snapshots_kept = [
            state.segment.snapshot for state in doc._history if state.segment.snapshot
        ]
        assert len(set(snapshot.after_path for snapshot in snapshots_kept)) == 2
        directories = {Path(snapshot.directory.name) for snapshot in snapshots_kept}
        for directory in directories:
            assert (directory / "before.pdf").is_file() and (directory / "after.pdf").is_file()
        for expected in reversed(stages[:-1]):
            assert doc.undo() and _render(doc) == expected
        assert not doc.undo()
        for expected in stages[1:]:
            assert doc.redo() and _render(doc) == expected
        assert not doc.redo()
    assert all(not directory.exists() for directory in directories)


def test_redo_rejects_altered_disk_bytes_then_reopens_verified_snapshot() -> None:
    with PdfDocument.from_bytes(_document()) as doc:
        assert pages.insert_blank(doc, 0, 220, 300)
        after_insert = _render(doc)
        snapshot_segment = doc._history[-1].segment
        assert pages.rotate(doc, [0], 90)
        after_rotate = _render(doc)
        assert doc.undo() and doc.undo()
        pending = snapshot_segment.snapshot.after_path
        sealed = pending.read_bytes()
        pending.write_bytes(_document("Corrupted replacement"))
        before = _render(doc)
        old_revision = doc.revision(0)
        with pytest.raises(PdfHistoryError, match="校验和"):
            doc.redo()
        assert _render(doc) == before and doc.revision(0) == old_revision and doc.can_redo
        pending.write_bytes(sealed)
        assert doc.redo() and _render(doc) == after_insert
        assert doc._pdf is not snapshot_segment.pdf  # The disk reopen is the active handle.
        assert doc.redo() and _render(doc) == after_rotate


def test_snapshot_writers_release_their_buffers_before_each_reopen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_write = snapshots.write_checkpoint
    original_open = snapshots._open_checkpoint
    writers: list[pymupdf.Document] = []
    reopens: list[pymupdf.Document] = []

    def observe_write(pdf: pymupdf.Document, path: Path) -> None:
        writers.append(pdf)
        original_write(pdf, path)

    def verify_released(data: bytes) -> pymupdf.Document:
        writer = writers[-1]
        assert writer.is_closed and writer.this is None and writer.stream is None
        reopened = original_open(data)
        reopens.append(reopened)
        return reopened

    monkeypatch.setattr(snapshots, "write_checkpoint", observe_write)
    monkeypatch.setattr(snapshots, "_open_checkpoint", verify_released)
    with PdfDocument.from_bytes(_document()) as doc:
        base = doc._pdf
        assert isinstance(base.stream, bytes)
        assert pages.insert_blank(doc, 1, 190, 275)
        after_insert = _render(doc)
        assert len(writers) == 2 and len(reopens) == 2
        assert doc.undo() and not base.is_closed and isinstance(base.stream, bytes)
        assert doc.redo() and _render(doc) == after_insert
        assert len(reopens) == 3 and doc._pdf is reopens[-1]
        assert reopens[-2].is_closed and reopens[-2].stream is None
    assert doc.is_closed and not doc.can_undo and not doc.can_redo
    assert all(native.is_closed and native.stream is None for native in (base, *reopens))
    doc.close()


def test_failed_snapshot_write_preserves_previous_redo_and_removes_partial_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_write = snapshots.write_checkpoint
    written: list[Path] = []

    def fail_after_write(pdf: pymupdf.Document, path: Path) -> None:
        written.append(path)
        if path.name == "after.pdf":
            path.write_bytes(b"partial")
            raise OSError("fixture disk failure")
        original_write(pdf, path)

    with PdfDocument.from_bytes(_document()) as doc:
        assert pages.rotate(doc, [0], 90)
        rotated = _render(doc)
        assert doc.undo()
        before = _render(doc)
        monkeypatch.setattr(snapshots, "write_checkpoint", fail_after_write)
        with pytest.raises(PdfHistoryError, match="fixture disk failure"):
            pages.insert_blank(doc, 1, 220, 300)
        assert len(written) == 2 and all(not path.exists() for path in written)
        assert not doc.is_dirty and doc.can_redo and _render(doc) == before
        assert doc.redo() and _render(doc) == rotated


def test_discarded_snapshot_cleanup_error_does_not_break_committed_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with PdfDocument.from_bytes(_document()) as doc:
        assert pages.insert_blank(doc, 0, 220, 300)
        directory = doc._history[-1].segment.snapshot.directory
        assert doc.undo()
        real_cleanup = TemporaryDirectory.cleanup

        def blocked_cleanup(folder: TemporaryDirectory[str]) -> None:
            if folder is directory:
                raise PermissionError("fixture lock")
            real_cleanup(folder)

        with monkeypatch.context() as patch:
            patch.setattr(TemporaryDirectory, "cleanup", blocked_cleanup)
            assert pages.move(doc, [0], 5)
            assert doc.is_dirty and not doc.can_redo and doc.page_count == 5
            assert _text(doc._pdf)[-1] == "Local page 1"
        directory.cleanup()


def test_extract_reopens_atomic_output_with_only_selected_pages(tmp_path: Path) -> None:
    source_path = tmp_path / "原件.pdf"
    payload = _document()
    source_path.write_bytes(payload)
    destination = tmp_path / "提取.pdf"
    destination.write_bytes(b"placeholder")
    with PdfDocument.open(source_path) as source:
        with pytest.raises(ValueError, match="覆盖"):
            pages.extract(source, [0], source_path)
        expected = [source.render(index, 1).samples for index in (1, 3)]
        assert pages.extract(source, [3, 1, 3], destination) == destination
        assert not source.is_dirty and not source.can_undo
        assert source_path.read_bytes() == payload
    with pymupdf.open(destination) as pdf:
        assert _text(pdf) == ["Local page 2", "Local page 4"]
        assert _labels(pdf) == ["Local-5", "Local-7"]
        assert [page.get_pixmap().samples for page in pdf] == expected


@pytest.mark.parametrize("editing_action", ["extract", "insert"])
@pytest.mark.parametrize("encrypted_source", [False, True])
def test_noncontiguous_page_copy_keeps_links_between_selected_pages(
    tmp_path: Path, editing_action: str, encrypted_source: bool
) -> None:
    uri = "https://example.invalid/link"
    with pymupdf.open(stream=_document(), filetype="pdf") as original:
        for sender, receiver, top in [(0, 2, 70), (0, 1, 100), (2, 0, 70)]:
            original[sender].insert_link(
                {
                    "kind": pymupdf.LINK_GOTO,
                    "from": pymupdf.Rect(24, top, 120, top + 20),
                    "page": receiver,
                    "to": pymupdf.Point(24, 48),
                }
            )
        original[2].insert_link(
            {"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(24, 100, 120, 120), "uri": uri}
        )
        payload = (
            original.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw="reader",
                owner_pw="owner",
                permissions=pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ASSEMBLE,
            )
            if encrypted_source
            else original.tobytes()
        )

    output = tmp_path / "selected-links.pdf"
    first_page = 2 if editing_action == "insert" else 0
    with PdfDocument.from_bytes(payload, "reader" if encrypted_source else None) as source:
        original_pages = _render(source)
        if editing_action == "insert":
            with PdfDocument.from_bytes(_document("Destination")) as destination:
                before_insert = _render(destination)
                assert pages.insert_from(destination, source, first_page, [2, 0])
                assert destination.undo() and _render(destination) == before_insert
                assert destination.redo()
                export_pdf(destination, output)
        else:
            pages.extract(source, [2, 0], output)
        assert not source.is_dirty and not source.can_undo and _render(source) == original_pages
        assert [link["page"] for link in source._pdf[0].get_links()] == [2, 1]

    with pymupdf.open(output) as copied:
        selected = [copied[first_page], copied[first_page + 1]]
        assert [page.get_text().strip() for page in selected] == ["Local page 1", "Local page 3"]
        assert [page.get_label() for page in selected] == ["Local-4", "Local-6"]
        assert [page.get_pixmap().samples for page in selected] == [
            original_pages[index][2] for index in (0, 2)
        ]
        first_links = selected[0].get_links()
        second_links = selected[1].get_links()
        assert [(link["kind"], link.get("page"), link.get("uri")) for link in first_links] == [
            (pymupdf.LINK_GOTO, first_page + 1, None)
        ]
        assert [(link["kind"], link.get("page"), link.get("uri")) for link in second_links] == [
            (pymupdf.LINK_GOTO, first_page, None),
            (pymupdf.LINK_URI, None, uri),
        ]
        assert first_links[0]["from"] == second_links[0]["from"] == pymupdf.Rect(24, 70, 120, 90)
        assert first_links[0]["to"] == second_links[0]["to"] == pymupdf.Point(24, 48)


@pytest.mark.parametrize(
    ("action", "target_index", "destination_type", "arguments"),
    [
        (True, 1, "/XYZ", [50, 80, 2]),
        (False, 2, "/FitH", [37]),
        (True, 2, "/FitR", [10, 20, 140, 170]),
    ],
)
def test_page_copy_preserves_exact_link_view_across_different_page_boxes(
    tmp_path: Path, action: bool, target_index: int, destination_type: str, arguments: list[int]
) -> None:
    source_path = tmp_path / "mixed-link-views.pdf"
    with pikepdf.Pdf.new() as pdf:
        start = pdf.add_blank_page(page_size=(320, 480))
        for _ in range(2):
            page = pdf.add_blank_page(page_size=(280, 340))
            page.obj.Rotate = 90
            page.obj.CropBox = pikepdf.Array([16, 30, 270, 300])
        target = pdf.pages[target_index]
        destination = pikepdf.Array([target.obj, pikepdf.Name(destination_type), *arguments])
        link = pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Link,
            Rect=pikepdf.Array([20, 50, 100, 88]),
        )
        if action:
            link.A = pikepdf.Dictionary(S=pikepdf.Name.GoTo, D=destination)
        else:
            link.Dest = destination
        if destination_type == "/FitR":
            link.Border = pikepdf.Array([0, 0, 3])
            link.C = pikepdf.Array([1, 0, 0])
        start.obj.Annots = pikepdf.Array([pdf.make_indirect(link)])
        pdf.save(source_path)

    output = tmp_path / "copied-link-view.pdf"
    with PdfDocument.open(source_path) as source:
        pages.extract(source, [target_index, 0], output)
    with pikepdf.open(output) as copied:
        copied_link = copied.pages[0].obj.Annots[0]
        view = copied_link.Dest if "/Dest" in copied_link else copied_link.A.D
        assert view[0].objgen == copied.pages[1].obj.objgen
        assert str(view[1]) == destination_type
        assert list(view)[2:] == arguments
        assert list(copied_link.Rect) == [20, 50, 100, 88]
        assert "/BS" not in copied_link
        if destination_type == "/FitR":
            assert list(copied_link.Border) == [0, 0, 3]
            assert list(copied_link.C) == [1, 0, 0]


@pytest.mark.visual
def test_extract_preserves_full_cff_glyphs_on_noncontiguous_pages(tmp_path: Path) -> None:
    font_path = Path(__file__).resolve().parents[2] / "assets/fonts/NotoSansSC-Regular.otf"
    font = pymupdf.Font(fontfile=str(font_path))
    selected = [0, 2]
    with pymupdf.open() as original:
        for number in range(3):
            page = original.new_page(width=300, height=240)
            writer = pymupdf.TextWriter(page.rect)
            writer.append(
                (25, 60), f"第 {number + 1} 页 中文渲染检查 123 ABC", font=font, fontsize=16
            )
            writer.write_text(page)
        payload = original.tobytes(deflate=True)
        expected_text = [original[index].get_text() for index in selected]
        expected_pixels = [original[index].get_pixmap(dpi=108).samples for index in selected]

    output = tmp_path / "extracted-cff.pdf"
    with PdfDocument.from_bytes(payload) as document:
        pages.extract(document, selected, output)
        assert not document.is_dirty and not document.can_undo
    with pymupdf.open(output) as extracted:
        assert not extracted.is_repaired
        assert [page.get_text() for page in extracted] == expected_text
        assert [page.get_pixmap(dpi=108).samples for page in extracted] == expected_pixels


def test_encrypted_document_native_blank_keeps_protection_and_denied_copy_is_blocked(
    tmp_path: Path,
) -> None:
    with (
        PdfDocument.from_bytes(_document(permissions=pymupdf.PDF_PERM_MODIFY), "reader") as doc,
        PdfDocument.from_bytes(_document("Restricted", permissions=0), "owner") as restricted,
        PdfDocument.from_bytes(_document("Plain")) as plain,
    ):
        assert pages.insert_blank(doc, 0, 180, 260)
        assert doc.is_encrypted and doc.page_size(0) == (180, 260)
        assert doc.undo() and doc.page_count == 5 and doc.is_encrypted
        assert doc.redo() and doc.page_count == 6 and doc.is_encrypted
        with pytest.raises(PdfHistoryError, match="加密 PDF"):
            pages.insert_from(doc, plain, 0, [0])
        with pytest.raises(PdfReadOnlyError, match="权限禁止"):
            pages.insert_from(plain, restricted, 0, [0])
        forbidden = tmp_path / "restricted.pdf"
        with pytest.raises(PdfReadOnlyError, match="权限禁止"):
            pages.extract(restricted, [0], forbidden)
        assert not forbidden.exists() and not plain.is_dirty
