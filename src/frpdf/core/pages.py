"""Page management actions on the current PDF document."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from frpdf.core.document import PdfDocument, PdfHistoryError, PdfReadOnlyError, _copy_pdf_graph
from frpdf.core.export import _FontSubsetError, _subset_fonts, _verify_page_rendering
from frpdf.core.snapshots import write_checkpoint

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Label:
    prefix: str
    style: str
    number: int


def _selection(document: PdfDocument, indexes: Iterable[int]) -> list[int]:
    if document.is_closed:
        raise PdfHistoryError("PDF 已关闭")
    count = document.page_count
    chosen = set()
    for index in indexes:
        if type(index) is not int or not 0 <= index < count:
            raise IndexError(f"页码超出 PDF 范围：{index}")
        chosen.add(index)
    return sorted(chosen)


def _boundary(document: PdfDocument, destination: int) -> None:
    if type(destination) is not int or not 0 <= destination <= document.page_count:
        raise IndexError(f"页面插入位置超出范围：{destination}")


def _copy_allowed(document: PdfDocument) -> None:
    if not document.is_encrypted:
        return
    kind, value = document._pdf.xref_get_key(-1, "Encrypt/P")
    if kind != "int":
        raise PdfReadOnlyError("无法确认此加密 PDF 的页面复制权限")
    permissions = int(value)
    if not (permissions & pymupdf.PDF_PERM_COPY and permissions & pymupdf.PDF_PERM_ASSEMBLE):
        raise PdfReadOnlyError("原 PDF 的权限禁止复制或提取页面")


def _read_labels(pdf: pymupdf.Document) -> list[_Label] | None:
    rules = {rule["startpage"]: rule for rule in pdf.get_page_labels()}
    if not rules:
        return None
    pages: list[_Label] = []
    label = _Label("", "D", 1)
    for index in range(pdf.page_count):
        rule = rules.get(index)
        if rule is not None:
            label = _Label(rule["prefix"], rule["style"], rule["firstpagenum"])
        if label.style not in ("", "D", "R", "r", "A", "a") or label.number < 1:
            raise PdfHistoryError("无法安全保留原 PDF 的页标签格式")
        pages.append(label)
        label = _Label(label.prefix, label.style, label.number + 1)
    return pages


def _write_labels(pdf: pymupdf.Document, labels: list[_Label]) -> None:
    # The high-level set_page_labels calls update_object, which is unsafe inside a journal step.
    rules: list[str] = []
    previous = None
    for index, label in enumerate(labels):
        if previous is not None and label == previous:
            continue
        values = [f"/P {pymupdf.get_pdf_str(label.prefix)}"]
        if label.style:
            values.extend((f"/S /{label.style}", f"/St {label.number}"))
        rules.append(f"{index} <<{' '.join(values)}>>")
        previous = _Label(label.prefix, label.style, label.number + bool(label.style))
    pdf.xref_set_key(pdf.pdf_catalog(), "PageLabels", f"<</Nums [{' '.join(rules)}]>>")


def _default_labels(count: int) -> list[_Label]:
    return [_Label("", "D", index + 1) for index in range(count)]


def rotate(document: PdfDocument, indexes: Iterable[int], angle: int) -> bool:
    """Rotate selected pages by a multiple of 90 degrees in one undo step."""
    chosen = _selection(document, indexes)
    if type(angle) is not int or angle % 90:
        raise ValueError("页面旋转角度必须是 90 度的整数倍")
    if not chosen or angle % 360 == 0:
        return False
    with document.operation("旋转页面"):
        for index in chosen:
            page = document._pdf[index]
            page.set_rotation((page.rotation + angle) % 360)
    return True


def delete(document: PdfDocument, indexes: Iterable[int]) -> bool:
    """Delete selected pages without removing the document's last remaining page."""
    chosen = _selection(document, indexes)
    if not chosen:
        return False
    if len(chosen) == document.page_count:
        raise ValueError("PDF 至少需要保留一页")
    labels = _read_labels(document._pdf)
    with document.operation("删除页面"):
        pdf = document._pdf
        pdf.delete_pages(chosen)
        if labels is not None:
            removed = set(chosen)
            _write_labels(
                pdf, [label for index, label in enumerate(labels) if index not in removed]
            )
    return True


def move(document: PdfDocument, indexes: Iterable[int], to_boundary: int) -> bool:
    """Move selected pages in their original order to a gap in the original page list."""
    chosen = _selection(document, indexes)
    _boundary(document, to_boundary)
    original = list(range(document.page_count))
    picked = set(chosen)
    remaining = [page for page in original if page not in picked]
    insertion = sum(page < to_boundary for page in remaining)
    reordered = remaining[:insertion] + chosen + remaining[insertion:]
    if reordered == original:
        return False

    labels = _read_labels(document._pdf)
    anchor = remaining[insertion] if insertion < len(remaining) else None
    with document.operation("移动页面"):
        pdf = document._pdf
        for page in chosen:
            current = original.index(page)
            destination = original.index(anchor) if anchor is not None else len(original)
            if current == destination - 1:
                continue
            pdf.move_page(current, destination if anchor is not None else -1)
            original.pop(current)
            original.insert(destination - (current < destination), page)
        if labels is not None:
            _write_labels(pdf, [labels[index] for index in reordered])
    return True


def insert_blank(document: PdfDocument, to_boundary: int, width: float, height: float) -> bool:
    """Insert one blank page at the specified gap using the supported editor path."""
    _boundary(document, to_boundary)
    if not all(isfinite(side) and side > 0 for side in (width, height)):
        raise ValueError("空白页的宽度和高度必须是有限的正数")
    labels = _read_labels(document._pdf)
    if document.is_encrypted:
        # MuPDF's primitive insertion works inside a journal and keeps the original encryption.
        with document.operation("插入空白页"):
            pdf = document._pdf
            mu = pymupdf.mupdf
            native = mu.pdf_document_from_fz_document(pdf.this)
            resources = mu.pdf_add_new_dict(native, 1)
            page = mu.pdf_add_page(
                native, mu.FzRect(0, 0, width, height), 0, resources, mu.FzBuffer()
            )
            mu.pdf_insert_page(native, to_boundary, page)
            pdf._reset_page_refs()
            _label_inserted(pdf, labels, None, to_boundary, 1)
    else:
        with document._snapshot_operation("插入空白页") as pdf:
            pdf.new_page(to_boundary, width=width, height=height)
            _label_inserted(pdf, labels, None, to_boundary, 1)
    return True


def _label_inserted(
    pdf: pymupdf.Document,
    existing: list[_Label] | None,
    inserted: list[_Label] | None,
    position: int,
    count: int,
) -> None:
    if existing is None and inserted is None:
        return
    labels = existing if existing is not None else _default_labels(pdf.page_count - count)
    new = (
        inserted
        if inserted is not None
        else [_Label("", "D", position + i + 1) for i in range(count)]
    )
    _write_labels(pdf, labels[:position] + new + labels[position:])


def _copy_pages(
    target: pymupdf.Document, source: pymupdf.Document, chosen: list[int], gap: int = 0
) -> None:
    first, last = chosen[0], chosen[-1]
    if last - first + 1 == len(chosen):
        target.insert_pdf(source, from_page=first, to_page=last, start_at=gap)
        _restore_link_views(target, source, first, last, gap)
        return

    # Separate insert_pdf calls drop internal links that cross their page ranges.
    # Select the pages on a detached copy so their common link map can be imported at once.
    with _copy_pdf_graph(source) as selected:
        selected.select(chosen)
        target.insert_pdf(selected, start_at=gap)
        _restore_link_views(target, selected, 0, len(chosen) - 1, gap)


def _restore_link_views(
    target: pymupdf.Document, source: pymupdf.Document, first: int, last: int, gap: int
) -> None:
    # MuPDF rebuilds GoTo annotations with /XYZ and transforms their target point
    # using the link's source page. Copy explicit view parameters in PDF coordinates.
    mu = pymupdf.mupdf
    source_pdf = mu.pdf_document_from_fz_document(source.this)
    target_pdf = mu.pdf_document_from_fz_document(target.this)
    graft = target_pdf.pdf_new_graft_map()
    for offset, source_index in enumerate(range(first, last + 1)):
        source_links = [
            link
            for link in source[source_index].get_links()
            if link["kind"] == pymupdf.LINK_GOTO and first <= link["page"] <= last
        ]
        if not source_links:
            continue
        target_links = [
            link for link in target[gap + offset].get_links() if link["kind"] == pymupdf.LINK_GOTO
        ]
        if len(target_links) != len(source_links):
            raise PdfHistoryError("无法核验复制后的内部链接")
        for original, copied in zip(source_links, target_links, strict=True):
            destination_index = gap + original["page"] - first
            if copied["page"] != destination_index or copied["xref"] <= 0:
                raise PdfHistoryError("复制后的内部链接目标与选中页面不一致")
            if original["xref"] <= 0:
                continue
            annotation = source_pdf.pdf_load_object(original["xref"])
            view = annotation.pdf_dict_gets("Dest")
            if not view.pdf_is_array():
                view = annotation.pdf_dict_gets("A").pdf_dict_gets("D")
            if not view.pdf_is_array() or view.pdf_array_len() < 2:
                continue
            count = view.pdf_array_len()
            destination = target_pdf.pdf_new_array(count)
            destination.pdf_array_push(
                target_pdf.pdf_new_indirect(target.page_xref(destination_index), 0)
            )
            for index in range(1, count):
                destination.pdf_array_push(graft.pdf_graft_mapped_object(view.pdf_array_get(index)))
            copied_annotation = target_pdf.pdf_load_object(copied["xref"])
            copied_annotation.pdf_dict_gets("A").pdf_dict_puts("D", destination)
            for key in ("AP", "AS", "Border", "BS", "C", "F", "H", "QuadPoints"):
                property_value = annotation.pdf_dict_gets(key)
                if property_value.pdf_is_null():
                    copied_annotation.pdf_dict_dels(key)
                else:
                    copied_annotation.pdf_dict_puts(
                        key, graft.pdf_graft_mapped_object(property_value)
                    )


def insert_from(
    document: PdfDocument, source: PdfDocument, to_boundary: int, indexes: Iterable[int]
) -> bool:
    """Copy selected source pages into this document as a single complete snapshot step."""
    chosen = _selection(source, indexes)
    _boundary(document, to_boundary)
    if not chosen:
        return False
    _copy_allowed(source)
    source_labels = _read_labels(source._pdf)
    existing = _read_labels(document._pdf)
    inserted = [source_labels[index] for index in chosen] if source_labels is not None else None
    with document._snapshot_operation("插入 PDF 页面") as pdf:
        _copy_pages(pdf, source._pdf, chosen, to_boundary)
        _label_inserted(pdf, existing, inserted, to_boundary, len(chosen))
    return True


def _write_extraction(
    source: pymupdf.Document,
    chosen: list[int],
    labels: list[_Label] | None,
    pending: Path,
    *,
    subset: bool,
) -> None:
    with pymupdf.open() as output:
        _copy_pages(output, source, chosen)
        if labels is not None:
            _write_labels(output, [labels[index] for index in chosen])
        changed_fonts = subset and _subset_fonts(output)
        write_checkpoint(output, pending)
    with pymupdf.open(pending) as reopened:
        if reopened.is_repaired or reopened.page_count != len(chosen):
            raise PdfHistoryError("提取文件重开后验证失败")
        if changed_fonts or not subset:
            _verify_page_rendering(source, reopened, source_pages=chosen)


def extract(document: PdfDocument, indexes: Iterable[int], path: Path | str) -> Path:
    """Export the selected pages to a separate PDF with atomic replacement."""
    chosen = _selection(document, indexes)
    if not chosen:
        raise ValueError("请选择要提取的页面")
    _copy_allowed(document)
    destination = Path(path)
    source = document.path
    if source is not None and (
        destination.resolve() == source.resolve()
        or (destination.is_file() and source.is_file() and destination.samefile(source))
    ):
        raise ValueError("提取文件不能覆盖当前 PDF")

    labels = _read_labels(document._pdf)
    with TemporaryDirectory(prefix="frpdf-extract-", dir=destination.parent) as directory:
        temporary = Path(directory) / "pages.pdf"
        try:
            _write_extraction(document._pdf, chosen, labels, temporary, subset=True)
        except _FontSubsetError as error:
            logger.warning("%s，改用原嵌入字体提取", error)
            try:
                _write_extraction(document._pdf, chosen, labels, temporary, subset=False)
            except _FontSubsetError as fallback_error:
                raise PdfHistoryError(
                    "提取后页面显示或文字发生变化，未写入文件"
                ) from fallback_error
        temporary.replace(destination)
    return destination
