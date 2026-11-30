"""Remap PDF outlines without losing the target page view."""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

_VIEW_ARGUMENTS = {
    "XYZ": 3,
    "Fit": 0,
    "FitB": 0,
    "FitH": 1,
    "FitBH": 1,
    "FitV": 1,
    "FitBV": 1,
    "FitR": 4,
}


@dataclass(frozen=True, slots=True)
class Bookmark:
    """A remapped outline row with optional target view data."""

    row: list[int | str | dict[str, object]]
    view: pymupdf.mupdf.PdfObj | None = None


def _view_array(
    item: pymupdf.mupdf.PdfObj,
    target: pymupdf.mupdf.PdfDocument,
    page_xref: int,
    graft: pymupdf.mupdf.PdfGraftMap,
) -> pymupdf.mupdf.PdfObj | None:
    view = item.pdf_dict_gets("Dest")
    if not view.pdf_is_array():
        view = item.pdf_dict_gets("A").pdf_dict_gets("D")
    if not view.pdf_is_array() or view.pdf_array_len() < 2:
        return None
    mode = view.pdf_array_get(1)
    count = view.pdf_array_len()
    if not mode.pdf_is_name() or _VIEW_ARGUMENTS.get(mode.pdf_to_name()) != count - 2:
        return None
    arguments = [view.pdf_array_get(index) for index in range(2, count)]
    if any(not (argument.pdf_is_number() or argument.pdf_is_null()) for argument in arguments):
        return None
    mapped = target.pdf_new_array(count)
    mapped.pdf_array_push(target.pdf_new_indirect(page_xref, 0))
    for value in [mode, *arguments]:
        mapped.pdf_array_push(graft.pdf_graft_mapped_object(value))
    return mapped


def mapped_bookmarks(
    source: pymupdf.Document,
    target: pymupdf.Document,
    chosen: tuple[int, ...],
    offset: int,
    file_title: str | None = None,
) -> list[Bookmark]:
    """Map supported source outlines to the selected output pages."""
    native = pymupdf.mupdf
    source_pdf = native.pdf_document_from_fz_document(source.this)
    target_pdf = native.pdf_document_from_fz_document(target.this)
    graft = target_pdf.pdf_new_graft_map()
    positions = {page + 1: offset + index + 1 for index, page in enumerate(chosen)}
    ancestor_levels: list[int] = []
    bookmarks = [Bookmark([1, file_title, offset + 1])] if file_title is not None else []
    for level, title, page, details in source.get_toc(simple=False):
        while ancestor_levels and ancestor_levels[-1] >= level:
            ancestor_levels.pop()
        new_page = positions.get(page)
        if page > 0 and new_page is None:
            continue
        settings = {
            key: details[key] for key in ("color", "italic", "bold", "collapse") if key in details
        }
        view = None
        if new_page is not None:
            settings["kind"] = pymupdf.LINK_GOTO
            if details.get("xref", 0) > 0:
                item = source_pdf.pdf_load_object(details["xref"])
                view = _view_array(item, target_pdf, target.page_xref(new_page - 1), graft)
        elif details.get("kind") == pymupdf.LINK_URI and isinstance(details.get("uri"), str):
            settings.update(kind=pymupdf.LINK_URI, uri=details["uri"])
        else:
            settings["kind"] = pymupdf.LINK_NONE
        ancestor_levels.append(level)
        new_level = len(ancestor_levels) + (file_title is not None)
        bookmarks.append(Bookmark([new_level, title, new_page or -1, settings], view))
    return bookmarks


def set_bookmarks(pdf: pymupdf.Document, bookmarks: list[Bookmark]) -> None:
    """Write the outline tree and preserve the original target view parameters."""
    if not bookmarks:
        return
    pdf.set_toc([bookmark.row for bookmark in bookmarks])
    native = pymupdf.mupdf.pdf_document_from_fz_document(pdf.this)
    for bookmark, row in zip(bookmarks, pdf.get_toc(simple=False), strict=True):
        if bookmark.view is not None:
            outline = native.pdf_load_object(row[3]["xref"])
            outline.pdf_dict_gets("A").pdf_dict_puts("D", bookmark.view)
