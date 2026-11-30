"""Verify reversible document steps, transaction failures and history branches."""

from pathlib import Path

import pymupdf
import pytest

from frpdf.core.document import PdfDocument, PdfHistoryError, PdfReadOnlyError


def _fixture(*, password: str | None = None, read_only: bool = False) -> bytes:
    with pymupdf.open() as pdf:
        for index in range(3):
            page = pdf.new_page(width=210 + index * 10, height=310)
            page.insert_text((30, 52), f"Page {index + 1}")
        pdf.set_metadata({"title": "Journal fixture", "author": "FRPDF"})
        pdf.set_xml_metadata("<frpdf>history</frpdf>")
        pdf.set_toc([[1, "First", 1], [1, "Last", 3]])
        pdf.set_page_labels([{"startpage": 0, "prefix": "P-", "style": "D"}])
        pdf.embfile_add("example.txt", b"FRPDF fixture", desc="Test attachment")
        if password is None:
            return pdf.tobytes()
        return pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=password,
            owner_pw="owner",
            permissions=pymupdf.PDF_PERM_PRINT if read_only else pymupdf.PDF_PERM_MODIFY,
        )


def _rotate(doc: PdfDocument, page: int, rotation: int) -> None:
    with doc.operation("Rotate page"):
        doc._pdf[page].set_rotation(rotation)


def _pixels(doc: PdfDocument) -> list[bytes]:
    return [doc.render(index, 1).samples for index in range(doc.page_count)]


def _catalog(doc: PdfDocument) -> tuple[object, ...]:
    pdf = doc._pdf
    return (
        pdf.metadata,
        pdf.get_xml_metadata(),
        pdf.get_toc(),
        pdf.get_page_labels(),
        pdf.embfile_get("example.txt"),
    )


def test_operation_groups_edits_and_tracks_revision_including_history_edges() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        baseline = _pixels(doc)
        assert doc.revision(1) == 0
        assert not doc.can_undo and not doc.can_redo and not doc.is_dirty
        assert not doc.undo() and not doc.redo()
        with doc.operation("Rotate two pages"):
            doc._pdf[0].set_rotation(90)
            doc._pdf[2].set_rotation(270)
        changed = _pixels(doc)
        assert changed != baseline
        assert doc.can_undo and not doc.can_redo and doc.is_dirty
        assert doc.revision(1) == 1
        assert doc.undo() and _pixels(doc) == baseline
        assert doc.revision(1) == 2 and not doc.is_dirty and doc.can_redo
        assert doc.redo() and _pixels(doc) == changed
        assert doc.revision(1) == 3 and doc.is_dirty and not doc.can_redo


def test_failed_native_operation_rolls_back_without_showing_failed_redo() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        baseline = _pixels(doc)
        _rotate(doc, 0, 90)
        valid = _pixels(doc)
        with pytest.raises(LookupError, match="failure"):
            with doc.operation("Fail after changes"):
                doc._pdf[0].set_rotation(180)
                doc._pdf.delete_page(2)
                raise LookupError("failure")
        assert doc.page_count == 3
        assert _pixels(doc) == valid and doc.revision(0) == 1
        assert not doc.can_redo and not doc.redo()
        assert doc.undo() and _pixels(doc) == baseline
        assert doc.redo() and _pixels(doc) == valid
        assert not doc.redo()


def test_empty_or_failed_branch_retains_valid_redo_and_metadata() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        _rotate(doc, 0, 90)
        _rotate(doc, 2, 180)
        after = _pixels(doc)
        assert doc.undo()
        before = _pixels(doc)
        catalog = _catalog(doc)
        revision = doc.revision(0)
        with doc.operation("No changes"):
            pass
        with pytest.raises(ValueError, match="failure"):
            with doc.operation("Fail after changing the branch"):
                doc._pdf[0].set_rotation(270)
                doc._pdf.delete_page(1)
                raise ValueError("failure")
        assert doc.can_redo and doc.revision(0) == revision
        assert _pixels(doc) == before and _catalog(doc) == catalog
        assert doc.redo() and _pixels(doc) == after


def test_branch_replaces_redo_and_undo_crosses_document_segments(tmp_path: Path) -> None:
    with PdfDocument.from_bytes(_fixture(), path=tmp_path / "source.pdf") as doc:
        baseline = _pixels(doc)
        original_catalog = _catalog(doc)
        _rotate(doc, 0, 90)
        anchor = _pixels(doc)
        _rotate(doc, 2, 180)
        doc.mark_saved()
        assert not doc.is_dirty
        assert doc.undo() and doc.is_dirty
        _rotate(doc, 1, 270)
        first_branch = _pixels(doc)
        assert doc.is_dirty and not doc.can_redo
        assert _catalog(doc) == original_catalog
        _rotate(doc, 2, 90)
        second_branch = _pixels(doc)
        doc.mark_saved()

        assert doc.undo() and _pixels(doc) == first_branch and doc.is_dirty
        assert doc.undo() and _pixels(doc) == anchor
        assert doc.undo() and _pixels(doc) == baseline and not doc.can_undo
        assert doc.redo() and _pixels(doc) == anchor
        assert doc.redo() and _pixels(doc) == first_branch and doc.is_dirty
        assert doc.redo() and _pixels(doc) == second_branch and not doc.is_dirty
        assert doc.path == tmp_path / "source.pdf"


def test_saved_checkpoint_distinguishes_branches_at_the_same_history_position() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        _rotate(doc, 0, 90)
        doc.mark_saved()
        assert doc.undo() and doc.is_dirty
        assert doc.redo() and not doc.is_dirty
        assert doc.undo()
        _rotate(doc, 1, 90)
        assert doc.is_dirty and not doc.can_redo


def test_metadata_cache_matches_undo_redo_and_failed_edits() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        with doc.operation("Rename document"):
            doc._pdf.set_metadata({"title": "Changed title"})
        assert doc._pdf.metadata["title"] == "Changed title"
        assert doc.undo()
        assert doc._pdf.metadata["title"] == "Journal fixture"
        assert doc.redo()
        assert doc._pdf.metadata["title"] == "Changed title"
        with pytest.raises(RuntimeError, match="boom"):
            with doc.operation("Fail renaming"):
                doc._pdf.set_metadata({"title": "Transient title"})
                raise RuntimeError("boom")
        assert doc._pdf.metadata["title"] == "Changed title" and not doc.can_redo


def test_read_only_pdf_rejects_changes_and_journal_remains_at_start() -> None:
    data = _fixture(password="secret", read_only=True)
    with PdfDocument.from_bytes(data, "secret") as doc:
        with pytest.raises(PdfReadOnlyError, match="只读"):
            _rotate(doc, 0, 90)
        assert doc.is_encrypted and doc.is_read_only
        assert doc.revision(0) == 0 and not doc.is_dirty and not doc.can_undo


def test_encrypted_history_refuses_unsafe_branch_and_preserves_redo() -> None:
    with PdfDocument.from_bytes(_fixture(password="secret"), "secret") as doc:
        _rotate(doc, 0, 90)
        pixels = _pixels(doc)
        assert doc.undo()
        with pytest.raises(PdfHistoryError, match="加密 PDF"):
            _rotate(doc, 2, 270)
        assert doc.is_encrypted and not doc.is_dirty and doc.can_redo
        assert doc.redo() and _pixels(doc) == pixels


def test_reentrant_history_mutations_rejected_without_discarding_outer_step() -> None:
    with PdfDocument.from_bytes(_fixture()) as doc:
        with doc.operation("Outer"):
            with pytest.raises(PdfHistoryError, match="正在执行"):
                _rotate(doc, 1, 180)
            for action in (doc.undo, doc.redo, doc.mark_saved, doc.close):
                with pytest.raises(PdfHistoryError):
                    action()
            doc._pdf[0].set_rotation(90)
        assert doc.can_undo and doc.revision(0) == 1
        assert doc.undo() and doc.revision(0) == 2
