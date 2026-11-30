"""Open, inspect and render an in-memory PDF."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from os.path import abspath
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import TYPE_CHECKING, Self

import pymupdf

from frpdf.core import snapshots
from frpdf.core.geometry import Rect as Rect
from frpdf.core.geometry import clip_display_rect
from frpdf.core.snapshots import PdfSnapshot, PdfSnapshotError, document_signature

if TYPE_CHECKING:
    from frpdf.core.export import SaveOptions

logger = logging.getLogger(__name__)


class PdfOpenError(Exception):
    """A PDF could not be read or opened."""


class InvalidPdfError(PdfOpenError):
    """The input is not a readable PDF with at least one page."""


class PdfPasswordRequired(PdfOpenError):
    """A protected PDF needs a password before its pages can be read."""


class PdfInvalidPassword(PdfOpenError):
    """The supplied password could not authenticate the protected PDF."""


class PdfReadOnlyError(RuntimeError):
    """The source PDF prohibits editing."""


class PdfHistoryError(RuntimeError):
    """The requested operation could not safely change the document history."""


@dataclass(frozen=True, slots=True)
class RenderedImage:
    """A packed RGB image with no dependency on a GUI toolkit."""

    width: int
    height: int
    stride: int
    samples: bytes


def _close_pdf(pdf: pymupdf.Document) -> None:
    if not pdf.is_closed:
        pdf.close()
    # PyMuPDF 2.1 closes the native handle but retains its Python buffer owner.
    # Release the bytes only after the handle has stopped borrowing them.
    if pdf.this is None:
        pdf.stream = None


@dataclass(slots=True, eq=False)
class _HistorySegment:
    pdf: pymupdf.Document
    snapshot: PdfSnapshot | None = None

    def close(self) -> None:
        _close_pdf(self.pdf)
        if self.snapshot is not None:
            self.snapshot.directory.cleanup()


@dataclass(frozen=True, slots=True)
class _HistoryState:
    segment: _HistorySegment
    position: int

    @property
    def pdf(self) -> pymupdf.Document:
        return self.segment.pdf


def _copy_pdf_graph(source: pymupdf.Document) -> pymupdf.Document:
    """Copy the document graph without serializing the live journal document."""
    mu = pymupdf.mupdf
    copy = pymupdf.open()
    try:
        native_source = mu.pdf_document_from_fz_document(source.this)
        original = native_source.pdf_trailer()
        destination = mu.pdf_document_from_fz_document(copy.this)
        destination.m_internal.version = max(destination.pdf_version(), native_source.pdf_version())
        trailer = destination.pdf_trailer()
        graft = destination.pdf_new_graft_map()
        structural = {
            "Size",
            "Prev",
            "XRefStm",
            "Type",
            "W",
            "Index",
            "Length",
            "Filter",
            "DecodeParms",
        }
        for key in source.xref_get_keys(-1):
            if key not in structural:
                trailer.pdf_dict_puts(
                    key, graft.pdf_graft_mapped_object(original.pdf_dict_gets(key))
                )
        copy.init_doc()
        if copy.page_count != source.page_count:
            raise PdfHistoryError("建立撤销分支后，页面数量与原文档不符")
        return copy
    except BaseException:
        copy.close()
        raise


def _is_populated_signature(value: pymupdf.mupdf.PdfObj) -> bool:
    if not value.pdf_is_dict() or value.pdf_dict_gets("Type").pdf_to_name() not in {"", "Sig"}:
        return False
    contents = value.pdf_dict_gets("Contents")
    if not contents.pdf_is_string() or (size := contents.pdf_to_str_len()) == 0:
        return False
    byte_range = value.pdf_dict_gets("ByteRange")
    length = byte_range.pdf_array_len()
    if length < 4 or length % 2:
        return False
    covered_bytes = 0
    for index in range(length):
        item = byte_range.pdf_array_get(index)
        if not item.pdf_is_int() or (number := item.pdf_to_int64()) < 0:
            return False
        if index % 2:
            covered_bytes += number
    if covered_bytes == 0:
        return False
    placeholder = pymupdf.mupdf.pdf_new_string("\x00" * size, size)
    return contents.pdf_objcmp_resolve(placeholder) != 0


def _find_populated_signatures(pdf: pymupdf.Document) -> bool:
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(pdf.this)
    catalog = native.pdf_trailer().pdf_dict_gets("Root")
    try:
        if _is_populated_signature(catalog.pdf_dict_gets("Perms").pdf_dict_gets("DocMDP")):
            return True
    except mu.FzErrorBase:
        logger.debug("无法读取 PDF 的认证签名", exc_info=True)

    fields = catalog.pdf_dict_gets("AcroForm").pdf_dict_gets("Fields")
    pending = [(fields.pdf_array_get(index), "") for index in range(fields.pdf_array_len())]
    visited: set[tuple[int, str]] = set()
    while pending:
        field, inherited_type = pending.pop()
        try:
            identity = field.pdf_to_num(), inherited_type
            if identity[0] > 0:
                if identity in visited:
                    continue
                visited.add(identity)
            if not field.pdf_is_dict():
                continue
            field_type = field.pdf_dict_gets("FT").pdf_to_name() or inherited_type
            if field_type == "Sig" and _is_populated_signature(field.pdf_dict_gets("V")):
                return True
            children = field.pdf_dict_gets("Kids")
            pending.extend(
                (children.pdf_array_get(index), field_type)
                for index in range(children.pdf_array_len())
            )
        except mu.FzErrorBase:
            logger.debug("无法读取 PDF 的签名字段", exc_info=True)
    return False


class PdfDocument:
    """One working PDF whose engine object belongs to the opening thread."""

    def __init__(
        self, pdf: pymupdf.Document, path: Path | None, *, opening_password: str | None = None
    ) -> None:
        self._pdf = pdf
        self.path = Path(abspath(path)) if path is not None else None
        self._opening_password = opening_password
        self._was_repaired = pdf.is_repaired
        first = _HistoryState(_HistorySegment(pdf), 0)
        self._history = [first]
        self._history_index = 0
        self._saved_state = first
        self._revision = 0
        self._editing = False
        self._signatures_cache: tuple[int, bool] | None = None

    @classmethod
    def open(cls, path: Path | str, password: str | None = None) -> Self:
        """Read a PDF into memory, releasing the source file before parsing it."""
        path = Path(abspath(path))
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise PdfOpenError(f"无法读取 PDF：{path}") from exc
        return cls.from_bytes(data, password, path=path)

    @classmethod
    def from_bytes(
        cls, data: bytes, password: str | None = None, *, path: Path | None = None
    ) -> Self:
        """Open immutable bytes, authenticate if needed and initialize the journal."""
        try:
            pdf = pymupdf.open(stream=bytes(data), filetype="pdf")
        except pymupdf.FileDataError as exc:
            raise InvalidPdfError("无法解析 PDF") from exc

        try:
            if not pdf.is_pdf:
                raise InvalidPdfError("文件内容不是 PDF")
            if password is None and pdf.needs_pass:
                raise PdfPasswordRequired("该 PDF 需要打开密码")
            protected = pdf.needs_pass or pdf.xref_get_key(-1, "Encrypt")[0] != "null"
            if password is not None and protected and not pdf.authenticate(password):
                raise PdfInvalidPassword("PDF 密码不正确")

            if pdf.page_count == 0:
                raise InvalidPdfError("PDF 没有页面")
            pdf.journal_enable()
            return cls(pdf, path, opening_password=(password or "") if protected else None)
        except BaseException:
            pdf.close()
            raise

    @property
    def page_count(self) -> int:
        """Return the number of pages in the document."""
        return self._pdf.page_count

    @property
    def is_repaired(self) -> bool:
        """Whether MuPDF repaired the source structure during opening."""
        return self._was_repaired

    @property
    def is_encrypted(self) -> bool:
        """Whether the now-readable PDF was encrypted in its original form."""
        return self._pdf.xref_get_key(-1, "Encrypt")[0] != "null"

    @property
    def has_signatures(self) -> bool:
        """Identify populated digital signatures without verifying their trust or integrity."""
        if self.is_closed:
            return False
        cached = self._signatures_cache
        if not self._editing and cached is not None and cached[0] == self._revision:
            return cached[1]
        try:
            present = _find_populated_signatures(self._pdf)
        except pymupdf.mupdf.FzErrorBase:
            logger.debug("无法读取 PDF 的数字签名", exc_info=True)
            present = False
        if not self._editing:
            self._signatures_cache = self._revision, present
        return present

    @property
    def is_read_only(self) -> bool:
        """Whether the PDF's permissions prohibit modifying it."""
        if self.is_encrypted:
            # MuPDF grants owner access after authentication. FRPDF applies the source limits.
            kind, permissions = self._pdf.xref_get_key(-1, "Encrypt/P")
            return kind != "int" or not bool(int(permissions) & pymupdf.PDF_PERM_MODIFY)
        return not bool(self._pdf.permissions & pymupdf.PDF_PERM_MODIFY)

    @property
    def is_closed(self) -> bool:
        """Whether this handle has already released its working document."""
        return self._pdf.is_closed

    def _check_page(self, page_no: int) -> None:
        if not 0 <= page_no < self.page_count:
            raise IndexError(f"页码超出 PDF 范围：{page_no}")

    def page_size(self, page_no: int) -> tuple[float, float]:
        """Return the displayed page size after crop and rotation, in points."""
        self._check_page(page_no)
        bounds = self._pdf.load_page(page_no).rect
        return bounds.width, bounds.height

    def render(self, page_no: int, scale: float, clip: Rect | None = None) -> RenderedImage:
        """Render one page at pixels per point, with an optional display-space clip."""
        self._check_page(page_no)
        if not isfinite(scale) or scale <= 0:
            raise ValueError("渲染比例须为有限的正数")

        page = self._pdf.load_page(page_no)
        area = None
        if clip is not None:
            if not all(isfinite(coord) for coord in clip):
                raise ValueError("裁剪区域坐标须为有限数值")
            area = pymupdf.Rect(clip) & page.rect
            if area.is_empty:
                raise ValueError("裁剪区域未覆盖页面")

        pixmap = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale), clip=area, colorspace=pymupdf.csRGB, alpha=False
        )
        return RenderedImage(pixmap.width, pixmap.height, pixmap.stride, pixmap.samples)

    def search_page(self, page_no: int, text: str) -> list[Rect]:
        """Find visible text rectangles in the same page coordinates used for rendering."""
        self._check_page(page_no)
        query = text.strip()
        if not query:
            return []
        if "\0" in query:
            raise ValueError("查找文字不能包含空字符")

        page = self._pdf.load_page(page_no)
        # Search on a prebuilt text page so MuPDF never writes a temporary /Rotate value.
        # A display list already incorporates both the page rotation and CropBox.
        display_list = page.get_displaylist()
        text_page = pymupdf.TextPage(display_list.get_textpage(pymupdf.TEXTFLAGS_SEARCH))
        text_page.parent = page
        bounds = page.rect
        return [
            visible
            for match in page.search_for(query, textpage=text_page)
            if (visible := clip_display_rect(match, bounds)) is not None
        ]

    def visual_object_bounds(self, page_no: int) -> tuple[Rect, ...]:
        """Return visible painted image and graphic bounds for the editor's hover hint."""
        self._check_page(page_no)
        page = self._pdf[page_no]
        records: list[tuple[str, tuple[float, float, float, float]]] = []
        device = pymupdf.JM_new_bbox_device(records, False)
        mu = pymupdf.mupdf
        # Run the same bbox device in display coordinates without changing /Rotate.
        try:
            mu.fz_run_page_contents(page.this, device, mu.FzMatrix(), mu.FzCookie())
        finally:
            mu.fz_close_device(device)
        return tuple(
            visible
            for kind, box in records
            if kind in {"fill-image", "fill-path", "stroke-path", "fill-shade"}
            and (visible := clip_display_rect(pymupdf.Rect(box), page.rect)) is not None
        )

    def revision(self, page_no: int) -> int:
        """Return the page cache generation after the latest history change."""
        self._check_page(page_no)
        return self._revision

    @property
    def can_undo(self) -> bool:
        """Whether the previous committed state can be restored."""
        return not self.is_closed and not self._editing and self._history_index > 0

    @property
    def can_redo(self) -> bool:
        """Whether the next committed state can be restored."""
        return (
            not self.is_closed
            and not self._editing
            and self._history_index < len(self._history) - 1
        )

    @property
    def is_dirty(self) -> bool:
        """Whether the current state differs from the saved checkpoint."""
        return self._history[self._history_index] is not self._saved_state

    def _check_history_access(self) -> None:
        if self.is_closed:
            raise PdfHistoryError("PDF 已关闭")
        if self._editing:
            raise PdfHistoryError("已有文档操作正在执行")

    def mark_saved(self) -> None:
        """Record the current history state after a completed save."""
        self._check_history_access()
        self._saved_state = self._history[self._history_index]

    def save_as(self, path: Path | str, options: SaveOptions | None = None) -> Path:
        """Save the current revision to a verified, fully rewritten PDF."""
        from frpdf.core.export import SaveOptions, save_document

        return save_document(self, path, options if options is not None else SaveOptions())

    @contextmanager
    def operation(self, name: str) -> Iterator[None]:
        """Commit one editor action, rolling back incomplete changes on failure."""
        self._check_edit_access(name)
        original = self._pdf
        original_segment = self._history[self._history_index].segment
        segment = original_segment
        if self.can_redo:
            # MuPDF drops Redo on the first write, even when the operation later fails.
            if self.is_encrypted:
                raise PdfHistoryError("无法安全建立加密 PDF 的撤销分支，请先重做已有操作")
            segment = _HistorySegment(_copy_pdf_graph(original))

        working = segment.pdf
        self._editing = True
        self._pdf = working
        committed = False
        try:
            if segment is not original_segment:
                working.journal_enable()
            before, _ = working.journal_position()
            working.journal_start_op(name)
            try:
                try:
                    yield
                finally:
                    working.journal_stop_op()
                position, _ = working.journal_position()
                if position != before:
                    working.init_doc()
            except BaseException:
                if working is original and working.journal_position()[0] > before:
                    # Native Undo also refreshes the page tree and invalidates cached objects.
                    working.journal_undo()
                    working.init_doc()
                raise
            if position != before:
                self._commit_history(_HistoryState(segment, position))
                committed = True
        finally:
            if segment is not original_segment and not committed:
                self._pdf = original
                segment.close()
            elif committed and original is not original_segment.pdf:
                _close_pdf(original)
            self._editing = False

    def _check_edit_access(self, name: str) -> None:
        self._check_history_access()
        if self.is_read_only:
            raise PdfReadOnlyError("该 PDF 为只读文件，无法修改")
        if not name or "\0" in name:
            raise ValueError("文档操作必须具有有效名称")

    @contextmanager
    def _snapshot_operation(self, name: str) -> Iterator[pymupdf.Document]:
        """Apply an incompatible page-tree edit on a separate whole-document snapshot."""
        self._check_edit_access(name)
        if self.is_encrypted:
            raise PdfHistoryError("此操作需要整文档快照，当前无法安全保留加密 PDF 的原始保护")
        directory = TemporaryDirectory(prefix="frpdf-history-", ignore_cleanup_errors=True)
        folder = Path(directory.name)
        candidate = None
        committed = False
        original = self._pdf
        original_segment = self._history[self._history_index].segment
        self._editing = True
        try:
            before_path, after_path = folder / "before.pdf", folder / "after.pdf"
            before_signature = document_signature(original)
            with _copy_pdf_graph(original) as scratch:
                snapshots.write_checkpoint(scratch, before_path)
            before, _ = snapshots.verify_checkpoint(before_path, before_signature)
            try:
                yield before
                after_signature = document_signature(before)
                snapshots.write_checkpoint(before, after_path)
            finally:
                _close_pdf(before)
            candidate, digest = snapshots.verify_checkpoint(after_path, after_signature)
            candidate.journal_enable()
            segment = _HistorySegment(candidate, PdfSnapshot(directory, digest))
            self._commit_history(_HistoryState(segment, 0))
            self._pdf = candidate
            committed = True
        except (OSError, PdfSnapshotError, pymupdf.FileDataError) as exc:
            raise PdfHistoryError(f"整文档快照失败：{exc}") from exc
        finally:
            self._editing = False
            if not committed:
                if candidate is not None:
                    _close_pdf(candidate)
                try:
                    directory.cleanup()
                except OSError:
                    logger.warning("未能清理失败的 PDF 撤销快照", exc_info=True)
            elif original is not original_segment.pdf:
                _close_pdf(original)

    def _commit_history(self, state: _HistoryState) -> None:
        end = self._history_index + 1
        discarded = self._history[end:]
        self._history[end:] = [state]
        self._history_index = end
        self._revision += 1
        kept = {entry.segment for entry in self._history}
        for segment in {entry.segment for entry in discarded} - kept:
            try:
                segment.close()
            except (OSError, RuntimeError, pymupdf.mupdf.FzErrorBase):
                # The replacement history is already committed, even if cleanup is deferred.
                logger.warning("未能清理已弃用的 PDF 撤销快照", exc_info=True)

    def undo(self) -> bool:
        """Restore the previous committed state and return whether it changed."""
        self._check_history_access()
        return self._move_history(-1) if self.can_undo else False

    def redo(self) -> bool:
        """Restore the next committed state and return whether it changed."""
        self._check_history_access()
        return self._move_history(1) if self.can_redo else False

    def _move_history(self, offset: int) -> bool:
        current = self._history[self._history_index]
        target_index = self._history_index + offset
        target = self._history[target_index]
        if target.segment is current.segment:
            if offset < 0:
                target.pdf.journal_undo()
            else:
                target.pdf.journal_redo()
            target.pdf.init_doc()
        if target.pdf.journal_position()[0] != target.position:
            raise PdfHistoryError("PDF 撤销记录与文档状态不一致")
        displayed = target.pdf
        if offset > 0 and target.segment is not current.segment and target.segment.snapshot:
            try:
                displayed = target.segment.snapshot.reopen()
            except (OSError, PdfSnapshotError, pymupdf.FileDataError) as exc:
                raise PdfHistoryError(f"无法从磁盘恢复重做快照：{exc}") from exc
            next_index = target_index + 1
            if (
                next_index == len(self._history)
                or self._history[next_index].segment is not target.segment
            ):
                # If there are no later native steps, the freshly opened file can own the journal.
                try:
                    displayed.journal_enable()
                except BaseException:
                    _close_pdf(displayed)
                    raise
                _close_pdf(target.pdf)
                target.segment.pdf = displayed
        if self._pdf is not current.pdf:
            _close_pdf(self._pdf)
        self._pdf = displayed
        self._history_index = target_index
        self._revision += 1
        return True

    def close(self) -> None:
        """Release the PDF handle. It is safe to close an already closed handle."""
        if self._editing:
            raise PdfHistoryError("文档操作结束前无法关闭 PDF")
        self._opening_password = None
        if self.is_closed:
            return
        if self._pdf is not self._history[self._history_index].pdf:
            _close_pdf(self._pdf)
        for segment in {state.segment for state in self._history}:
            segment.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
