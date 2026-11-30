"""Regressions for lossless, atomic PDF publication."""

from io import BytesIO
from pathlib import Path
from typing import cast

import pikepdf
import pymupdf
import pytest
from fontTools.ttLib import TTFont

from frpdf.core.document import PdfDocument
from frpdf.core.export import (
    EncryptionChoice,
    PdfSaveBusyError,
    PdfSaveError,
    SaveOptions,
    export_pdf,
    save_document,
)
from frpdf.core.pages import rotate


def _sample(*, algorithm: int | None = None, user: str = "reader") -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page(width=240, height=360).insert_text((40, 55), "FIRST PAGE")
        pdf.new_page(width=320, height=400).insert_text((40, 55), "SECOND PAGE")
        pdf.set_metadata({"author": "Sample author", "title": "Sample title"})
        pdf.set_xml_metadata("<sample><name>Metadata</name></sample>")
        pdf.set_toc([[1, "Second", 2]])
        pdf.set_page_labels([{"startpage": 0, "prefix": "P-", "style": "D", "firstpagenum": 3}])
        pdf.embfile_add("note.txt", b"Attached example")
        pdf.xref_set_key(pdf.pdf_catalog(), "PageMode", "/UseOutlines")
        if algorithm is None:
            return pdf.tobytes()
        return pdf.tobytes(
            encryption=algorithm,
            user_pw=user,
            owner_pw="owner",
            permissions=pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_PRINT,
        )


def _renders(document: PdfDocument) -> tuple[bytes, ...]:
    return tuple(document.render(index, 1.25).samples for index in range(document.page_count))


def test_save_preserves_font_that_prohibits_subsetting(tmp_path: Path) -> None:
    source_font = BytesIO(pymupdf.Font("china-ss").buffer)
    protected_font = BytesIO()
    with TTFont(source_font) as font:
        font["OS/2"].fsType = 0x0100
        font.save(protected_font)

    with pymupdf.open() as pdf:
        page = pdf.new_page()
        writer = pymupdf.TextWriter(page.rect)
        writer.append((40, 55), "保护字体", font=pymupdf.Font(fontbuffer=protected_font.getvalue()))
        writer.write_text(page)
        before = pdf.extract_font(page.get_fonts()[0][0])[3]
        source = pdf.tobytes()

    output = tmp_path / "preserved.pdf"
    with PdfDocument.from_bytes(source) as document:
        document.save_as(output)
    with pymupdf.open(output) as pdf:
        assert pdf[0].get_text().strip() == "保护字体"
        assert pdf.extract_font(pdf[0].get_fonts()[0][0])[3] == before


def test_save_retains_both_sides_of_the_live_history(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(_sample())
    saved = tmp_path / "另存为.pdf"
    with PdfDocument.open(source) as document:
        page_mode = document._pdf.xref_get_key(document._pdf.pdf_catalog(), "PageMode")
        before = _renders(document)
        rotate(document, (0,), 90)
        middle = _renders(document)
        rotate(document, (1,), 180)
        after = _renders(document)
        assert document.undo()

        assert document.save_as(saved) == saved
        assert document.path == saved and not document.is_dirty
        assert document.can_undo and document.can_redo
        with PdfDocument.open(saved) as reopened:
            assert _renders(reopened) == middle and not reopened.is_repaired
            assert reopened._pdf.get_toc() == [[1, "Second", 2]]
            assert reopened._pdf[0].get_label() == "P-3"
            assert reopened._pdf.get_xml_metadata() == "<sample><name>Metadata</name></sample>"
            assert reopened._pdf.embfile_get("note.txt") == b"Attached example"
            assert reopened._pdf.xref_get_key(reopened._pdf.pdf_catalog(), "PageMode") == page_mode
        with pikepdf.open(saved) as reopened:
            assert reopened.check_pdf_syntax() == []
            assert "/Prev" not in reopened.trailer

        assert document.undo() and _renders(document) == before and document.is_dirty
        assert document.redo() and _renders(document) == middle and not document.is_dirty
        assert document.redo() and _renders(document) == after and document.is_dirty


def test_blocked_replace_keeps_original_restartable_and_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "locked.pdf"
    original_bytes = _sample()
    source.write_bytes(original_bytes)

    def blocked(pending: Path, destination: Path) -> None:
        assert pending.parent.parent == source.parent
        assert destination == source
        raise PermissionError("simulated sharing violation")

    with PdfDocument.open(source) as document:
        rotate(document, (0,), 90)
        monkeypatch.setattr("frpdf.core.export.os.replace", blocked)
        with pytest.raises(PdfSaveBusyError, match="占用"):
            save_document(document)
        assert source.read_bytes() == original_bytes
        assert document.path == source and document.is_dirty
        assert document.undo() and document.redo()
        assert not list(tmp_path.glob("frpdf-save-*"))


def test_opened_path_survives_a_working_directory_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_dir = tmp_path / "open-here"
    other_dir = tmp_path / "save-here"
    source_dir.mkdir()
    other_dir.mkdir()
    source = source_dir / "input.pdf"
    source.write_bytes(_sample())
    monkeypatch.chdir(source_dir)
    with PdfDocument.open("input.pdf") as document:
        rotate(document, (0,), 90)
        monkeypatch.chdir(other_dir)
        with pytest.raises(PdfSaveError, match="不能覆盖当前 PDF"):
            export_pdf(document, source)
        assert save_document(document) == source
        assert not (other_dir / source.name).exists()


@pytest.mark.parametrize(
    "algorithm",
    [
        pymupdf.PDF_ENCRYPT_RC4_40,
        pymupdf.PDF_ENCRYPT_RC4_128,
        pymupdf.PDF_ENCRYPT_AES_128,
        pymupdf.PDF_ENCRYPT_AES_256,
    ],
)
@pytest.mark.parametrize(
    ("user", "opening"), [("reader", "reader"), ("reader", "owner"), ("", None)]
)
def test_keep_preserves_original_passwords_and_permission_bits(
    tmp_path: Path, algorithm: int, user: str, opening: str | None
) -> None:
    protected = tmp_path / "protected.pdf"
    with PdfDocument.from_bytes(_sample(algorithm=algorithm, user=user), opening) as document:
        permissions = document._pdf.xref_get_key(-1, "Encrypt/P")
        rotate(document, (0,), 90)
        wanted = _renders(document)
        export_pdf(document, protected, SaveOptions(encryption=EncryptionChoice.KEEP))
        assert document.is_dirty and document.path is None

    with pymupdf.open(protected) as locked:
        assert not locked.authenticate("wrong")
    for password in (user, "owner"):
        with PdfDocument.open(protected, password) as reopened:
            assert reopened.is_encrypted and _renders(reopened) == wanted
            assert reopened._pdf.xref_get_key(-1, "Encrypt/P") == permissions
            assert reopened._pdf.embfile_get("note.txt") == b"Attached example"


def test_encrypted_export_requires_a_valid_choice_and_clears_only_requested_metadata(
    tmp_path: Path,
) -> None:
    output = tmp_path / "export.pdf"
    output.write_bytes(b"previous target")
    with PdfDocument.from_bytes(_sample(algorithm=pymupdf.PDF_ENCRYPT_AES_256), "reader") as doc:
        with pytest.raises(PdfSaveError, match="加密|密码保护"):
            export_pdf(doc, output)
        invalid = cast(EncryptionChoice, "keepp")
        with pytest.raises(PdfSaveError, match="加密|密码保护"):
            export_pdf(doc, output, SaveOptions(encryption=invalid))
        assert output.read_bytes() == b"previous target"

        options = SaveOptions(clear_metadata=True, encryption=EncryptionChoice.REMOVE)
        export_pdf(doc, output, options)
        assert doc.is_encrypted and doc._pdf.metadata["author"] == "Sample author"
        with pymupdf.open(output) as cleared:
            assert not cleared.needs_pass and cleared.xref_get_key(-1, "Encrypt")[0] == "null"
            assert not cleared.metadata["author"] and not cleared.get_xml_metadata()
            assert cleared.embfile_get("note.txt") == b"Attached example"


def test_save_preserves_pdf_2_header(tmp_path: Path) -> None:
    payload = _sample()
    payload = payload.replace(payload.splitlines()[0], b"%PDF-2.0", 1)
    target = tmp_path / "pdf-2.pdf"
    with PdfDocument.from_bytes(payload) as document:
        export_pdf(document, target)
    assert target.read_bytes().startswith(b"%PDF-2.0")


@pytest.mark.visual
def test_export_keeps_full_cff_glyphs_painted(tmp_path: Path) -> None:
    font_path = Path(__file__).resolve().parents[2] / "assets/fonts/NotoSansSC-Regular.otf"
    font = pymupdf.Font(fontfile=str(font_path))
    with pymupdf.open() as source:
        page = source.new_page()
        writer = pymupdf.TextWriter(page.rect)
        writer.append((52, 105), "中文信息文件留存 渲染检查 漢字 123 ABC", font=font, fontsize=19)
        writer.write_text(page)
        payload = source.tobytes(deflate=True)

    with pymupdf.open(stream=payload, filetype="pdf") as source:
        before = source[0].get_pixmap(dpi=108).samples
        text = source[0].get_text()

    output = tmp_path / "cff-export.pdf"
    with PdfDocument.from_bytes(payload) as doc:
        export_pdf(doc, output)
    with pymupdf.open(output) as saved:
        assert saved[0].get_text() == text
        assert saved[0].get_pixmap(dpi=108).samples == before
