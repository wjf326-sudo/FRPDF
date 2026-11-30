"""共享 Form、嵌套 Form、共享内容流和保存重开的试验校验。"""

from pathlib import Path

import pymupdf
import pytest
from spikes.text_trial import apply_trial, iter_targets
from spikes.trial_integrity import IntegrityFailure, SharedPageIndex, check_saved_copy

CORPUS = Path(__file__).resolve().parents[1] / "tests/corpus/synthetic"


def test_shared_header_is_protected_and_private_body_can_change() -> None:
    data = (CORPUS / "shared_form_header.pdf").read_bytes()
    with (
        pymupdf.open(stream=data, filetype="pdf") as original,
        pymupdf.open(stream=data, filetype="pdf") as edited,
    ):
        index = SharedPageIndex.build(original)
        edited[0].insert_text((100, 500), "only target page")
        index.check(edited, 0)
        form = original[0].get_xobjects()[0][0]
        edited.update_stream(form, b"q Q")
        with pytest.raises(IntegrityFailure, match="第 2 页"):
            index.check(edited, 0)


def test_nested_shared_form_is_protected() -> None:
    with pymupdf.open() as source, pymupdf.open() as document:
        source.new_page().insert_text((15, 45), "nested")
        for _ in range(2):
            page = document.new_page()
            page.show_pdf_page(page.rect, source, 0)
        data = document.tobytes()
    with (
        pymupdf.open(stream=data, filetype="pdf") as original,
        pymupdf.open(stream=data, filetype="pdf") as edited,
    ):
        nested = {xref for xref, _, parent, _ in original[0].get_xobjects() if parent != 0}
        nested.intersection_update(xref for xref, *_ in original[1].get_xobjects())
        assert len(nested) == 1
        index = SharedPageIndex.build(original)
        edited.update_stream(nested.pop(), b"q Q")
        with pytest.raises(IntegrityFailure, match="跨页"):
            index.check(edited, 0)


def test_shared_page_contents_are_protected() -> None:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 60), "shared")
        doc.fullcopy_page(0)
        doc[1].set_contents(doc[0].get_contents()[0])
        data = doc.tobytes()
    with (
        pymupdf.open(stream=data, filetype="pdf") as original,
        pymupdf.open(stream=data, filetype="pdf") as edited,
    ):
        index = SharedPageIndex.build(original)
        edited.update_stream(edited[0].get_contents()[0], b"q Q")
        with pytest.raises(IntegrityFailure, match="跨页"):
            index.check(edited, 0)


@pytest.mark.visual
def test_save_reopen_checks_all_pages_and_removes_temporary_pdf(tmp_path: Path) -> None:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 60), "original")
        doc.new_page().insert_text((40, 80), "second")
        doc[0].set_rotation(90)
        doc[0].insert_text((100, 260), "replacement")
        doc.journal_enable()
        check_saved_copy(doc, 0, tmp_path)
        assert doc.journal_position() == (0, 0)
        assert list(tmp_path.iterdir()) == []


@pytest.mark.visual
def test_long_edit_with_two_noto_buffers_keeps_glyphs_after_save(tmp_path: Path) -> None:
    data = (CORPUS / "subset_font.pdf").read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        target = iter_targets(doc[0])[0]
        apply_trial(doc, 0, target, "long", CORPUS.parents[2] / "assets/fonts")
        check_saved_copy(doc, 0, tmp_path)


@pytest.mark.parametrize("native_ok", [True, False])
def test_subset_exception_restarts_from_fresh_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native_ok: bool
) -> None:
    modes = []

    def simulate_subset(doc: pymupdf.Document, *, fallback: bool) -> None:
        modes.append(fallback)
        if fallback:
            doc.update_stream(doc[0].get_contents()[0], b"q Q")
            raise ValueError("invalid literal for int() with base 10: CIDFontType2")
        if not native_ok:
            raise RuntimeError("native CFF failure")

    monkeypatch.setattr(pymupdf.Document, "subset_fonts", simulate_subset)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 60), "original glyphs")
        if native_ok:
            assert check_saved_copy(doc, 0, tmp_path) == "native-after-subset-error"
        else:
            with pytest.raises(IntegrityFailure, match="ValueError.*RuntimeError"):
                check_saved_copy(doc, 0, tmp_path)
        assert modes == [True, False]
