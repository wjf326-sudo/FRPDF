"""Create private PDF streams and resource bindings for text editing."""

import re

import pymupdf as pdf

from frpdf.core.geometry import donor_page_placement


def new_stream(doc: pdf.Document, data: bytes) -> int:
    """分配独立的 PDF 流并返回 xref。"""
    # 2.1 的 get_new_xref() 会在进行中的操作内查询 undo 步数并报错。
    native = pdf.mupdf.pdf_document_from_fz_document(doc.this)
    buffer = pdf.mupdf.fz_new_buffer_from_copied_data(data)
    new_object = pdf.mupdf.pdf_add_stream(native, buffer, pdf.mupdf.pdf_new_dict(native, 1), 0)
    return pdf.mupdf.pdf_to_num(new_object)


def bind_source_fonts(page: pdf.Page, xrefs: set[int]) -> dict[int, str]:
    """给已存在的字体分配可用于本页内容流的资源名，保留其他页面的资源绑定。"""
    mu = pdf.mupdf
    native = mu.pdf_document_from_fz_document(page.parent.this)
    page_dict = mu.pdf_load_object(native, page.xref)
    resources = mu.pdf_dict_gets_inheritable(page_dict, "Resources")
    fonts = mu.pdf_dict_gets(resources, "Font")
    names: dict[int, str] = {}
    for i in range(mu.pdf_dict_len(fonts)):
        xref = mu.pdf_to_num(mu.pdf_dict_get_val(fonts, i))
        key = mu.pdf_to_name(mu.pdf_dict_get_key(fonts, i))
        if xref in xrefs and re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            names[xref] = key
    missing = xrefs.difference(names)
    if missing:
        private_fonts = (
            mu.pdf_copy_dict(fonts) if mu.pdf_is_dict(fonts) else mu.pdf_new_dict(native, 1)
        )
        private_resources = (
            mu.pdf_copy_dict(resources) if mu.pdf_is_dict(resources) else mu.pdf_new_dict(native, 1)
        )
        for xref in sorted(missing):
            if not 0 < xref < page.parent.xref_length():
                raise ValueError("原字体引用无效")
            font = mu.pdf_load_object(native, xref)
            if mu.pdf_to_name(mu.pdf_dict_gets(font, "Type")) != "Font":
                raise ValueError("原资源不再指向字体")
            entry = mu.ll_pdf_get_xref_entry_no_change(native.m_internal, xref)
            # 对象流内的条目使用第 0 代，entry.gen 在此时存的是对象流中的索引。
            generation = 0 if entry.type == "o" else entry.gen
            name = f"FRPDFSource{xref}"
            while not mu.pdf_is_null(mu.pdf_dict_gets(private_fonts, name)):
                name += "_"
            mu.pdf_dict_puts(private_fonts, name, mu.pdf_new_indirect(native, xref, generation))
            names[xref] = name
        mu.pdf_dict_puts(private_resources, "Font", private_fonts)
        mu.pdf_dict_puts(page_dict, "Resources", private_resources)
    return names


def isolate_page_contents(page: pdf.Page) -> None:
    """Give a mutable engine operation a fresh stream instead of shared /Contents."""
    page.set_contents(new_stream(page.parent, page.read_contents()))


def protect_page_resources(page: pdf.Page, *categories: str) -> pdf.mupdf.PdfObj:
    """Install page-owned copies of the effective resource dictionary and named children."""
    mu = pdf.mupdf
    native = mu.pdf_document_from_fz_document(page.parent.this)
    page_dict = mu.pdf_load_object(native, page.xref)
    effective = mu.pdf_dict_gets_inheritable(page_dict, "Resources")
    resources = (
        mu.pdf_copy_dict(effective) if mu.pdf_is_dict(effective) else mu.pdf_new_dict(native, 1)
    )
    for category in categories:
        current = mu.pdf_dict_gets(effective, category)
        copied = (
            mu.pdf_copy_dict(current) if mu.pdf_is_dict(current) else mu.pdf_new_dict(native, 1)
        )
        mu.pdf_dict_puts(resources, category, copied)
    mu.pdf_dict_puts(page_dict, "Resources", resources)
    return resources


def append_donor_page(page: pdf.Page, donor: pdf.Page) -> None:
    """Append an equal-size detached text page as a private Form and fresh /Contents."""
    if page.parent == donor.parent:
        raise ValueError("文字生成页必须位于独立文档")
    if page.rotation or donor.rotation or not page.rect.is_valid or not donor.rect.is_valid:
        raise ValueError("文字生成页需要有效的未旋转页框")
    if abs(page.rect - donor.rect) > 0.001:
        raise ValueError("文字生成页与目标页尺寸不一致")
    data = donor.read_contents()
    if not data:
        return

    # show_pdf_page() mutates the current resource and Contents objects and its
    # Python wrapper queries Undo during an active journal operation in 2.1.
    mu = pdf.mupdf
    target = mu.pdf_document_from_fz_document(page.parent.this)
    source = mu.pdf_document_from_fz_document(donor.parent.this)
    donor_page = mu.pdf_load_object(source, donor.xref)
    donor_resources = mu.pdf_dict_gets_inheritable(donor_page, "Resources")
    graft = target.pdf_new_graft_map()
    resources = graft.pdf_graft_mapped_object(donor_resources)
    bounds, matrix = donor_page_placement(page, donor)
    form = mu.pdf_new_xobject(
        target,
        mu.FzRect(*bounds),
        mu.FzMatrix(*matrix),
        resources,
        mu.fz_new_buffer_from_copied_data(data),
    )

    xobjects = mu.pdf_dict_gets(protect_page_resources(page, "XObject"), "XObject")
    name = f"FRPDFText{mu.pdf_to_num(form)}"
    while not mu.pdf_is_null(mu.pdf_dict_gets(xobjects, name)):
        name += "_"
    mu.pdf_dict_puts(xobjects, name, form)
    wrapped = b"q\n" + page.read_contents() + f"\nQ\nq /{name} Do Q\n".encode("ascii")
    page.set_contents(new_stream(page.parent, wrapped))
