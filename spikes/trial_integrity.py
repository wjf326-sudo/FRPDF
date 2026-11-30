"""阶段 0.2/0.3 的跨页共享资源与保存重开校验。"""

from __future__ import annotations

import hashlib
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf


class IntegrityFailure(Exception):
    """跨页编辑或保存校验发现差异。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _indirect(doc: pymupdf.Document, owner: int, key: str) -> int | None:
    tag, value = doc.xref_get_key(owner, key)
    return int(value.split()[0]) if tag == "xref" else None


def _resource_objects(doc: pymupdf.Document, owner: int) -> set[int]:
    refs = set()
    for key in ("Resources", "Resources/XObject", "Resources/Font", "Resources/ExtGState"):
        if (ref := _indirect(doc, owner, key)) is not None:
            refs.add(ref)
    return refs


def _page_objects(page: pymupdf.Page) -> set[int]:
    doc = page.parent
    refs = set(page.get_contents())
    # /Contents 也可能是间接数组。多个页面可以复用数组及其中的流。
    if (array_or_stream := _indirect(doc, page.xref, "Contents")) is not None:
        refs.add(array_or_stream)
    owner = page.xref
    ancestors = {owner}
    while doc.xref_get_key(owner, "Resources")[0] == "null":
        parent = _indirect(doc, owner, "Parent")
        if parent is None or parent in ancestors:
            break
        owner = parent
        ancestors.add(owner)
    if owner != page.xref:
        refs.add(owner)
    refs.update(_resource_objects(doc, owner))
    # MuPDF 的 get_xobjects() 同时枚举每个 Form 及其间接嵌套的 Form。
    for xref, *_ in page.get_xobjects():
        if xref > 0:
            refs.add(xref)
            refs.update(_resource_objects(doc, xref))
    return refs


def _object_digest(doc: pymupdf.Document, xref: int) -> bytes:
    digest = hashlib.sha256(doc.xref_object(xref, compressed=True).encode("utf-8"))
    if doc.xref_is_stream(xref):
        digest.update(doc.xref_stream_raw(xref))
    return digest.digest()


@dataclass(frozen=True)
class _PageState:
    geometry: tuple[object, ...]
    text_positions: bytes
    pixels: bytes


def _page_state(page: pymupdf.Page) -> _PageState:
    # get_textpage() 临时改写 /Rotate，开启 journal 后在操作外调用会报错。
    # DisplayList 在显示坐标中提取文字，允许直接检查工作文档而不修改页面。
    display = page.get_displaylist(annots=False)
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    extracted = pymupdf.TextPage(display.get_textpage(flags=flags)).extractRAWDICT()
    digest = hashlib.sha256()
    for block in extracted["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    record = (char["c"], *char["origin"], *char["bbox"])
                    digest.update(repr(record).encode("utf-8"))
                    digest.update(b"\0")
    pixmap = page.get_pixmap(dpi=144, alpha=False)
    return _PageState(
        (tuple(page.mediabox), tuple(page.cropbox), page.rotation, pixmap.width, pixmap.height),
        digest.digest(),
        hashlib.sha256(pixmap.samples_mv).digest(),
    )


@dataclass
class SharedPageIndex:
    """缓存输入文件中共享的内容流、Form 及其资源字典。原文档需保持打开。"""

    original: pymupdf.Document
    shared_by_page: list[set[int]]
    users: dict[int, set[int]]
    digests: dict[int, bytes]
    states: dict[int, _PageState] = field(default_factory=dict)

    @classmethod
    def build(cls, original_doc: pymupdf.Document) -> SharedPageIndex:
        refs_by_page = [_page_objects(page) for page in original_doc]
        users: dict[int, set[int]] = defaultdict(set)
        for page_no, refs in enumerate(refs_by_page):
            for ref in refs:
                users[ref].add(page_no)
        shared = {ref: pages for ref, pages in users.items() if len(pages) > 1}
        digests = {ref: _object_digest(original_doc, ref) for ref in shared}
        return cls(
            original_doc, [refs.intersection(shared) for refs in refs_by_page], shared, digests
        )

    def check(self, edited_doc: pymupdf.Document, page_no: int) -> None:
        """比对原 xref 编号仍然有效的工作副本，有共享对象改动时核对其他使用页。"""
        if edited_doc.page_count != len(self.shared_by_page):
            raise IntegrityFailure("跨页校验发现页数变化")
        affected: set[int] = set()
        for ref in self.shared_by_page[page_no]:
            if _object_digest(edited_doc, ref) != self.digests[ref]:
                affected.update(self.users[ref])
        for other in sorted(affected - {page_no}):
            if other not in self.states:
                self.states[other] = _page_state(self.original[other])
            if self.states[other] != _page_state(edited_doc[other]):
                raise IntegrityFailure(f"跨页共享资源改变了第 {other + 1} 页")


def _verify_saved(edited: pymupdf.Document, saved: Path, target_page: int) -> None:
    with pymupdf.open(saved) as reopened:
        if reopened.is_repaired or reopened.page_count != edited.page_count:
            raise IntegrityFailure("完整保存后重开需修复或页数变化")
        order = [target_page, *(i for i in range(reopened.page_count) if i != target_page)]
        for i in order:
            before = _page_state(edited[i])
            after = _page_state(reopened[i])
            for attr, label in (
                ("geometry", "页面框"),
                ("text_positions", "文字或坐标"),
                ("pixels", "像素"),
            ):
                if getattr(before, attr) != getattr(after, attr):
                    raise IntegrityFailure(f"保存重开后第 {i + 1} 页{label}变化")


def check_saved_copy(edited_doc: pymupdf.Document, page_no: int, temp_dir: Path) -> str:
    """逐页精确比对，返回验证通过的子集化方式；两条路径都失败则报错。"""
    temp_dir.mkdir(parents=True, exist_ok=True)
    editable = edited_doc.tobytes()
    with tempfile.TemporaryDirectory(dir=temp_dir, prefix="reopen-") as folder:
        failures = []
        retry = "native-after-mismatch"
        for fallback in (True, False):
            method = "fonttools" if fallback else retry
            path = Path(folder) / f"{method}.pdf"
            with pymupdf.open(stream=editable, filetype="pdf") as export:
                # fontTools 回退按名称收集字形，同名字体的两个不同二进制可能互相干扰。
                # 从未子集化的同一份内存状态重试；原生路径可能保留较大的 CFF 字体。
                try:
                    export.subset_fonts(fallback=fallback)
                except (ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase) as exc:
                    failures.append(f"{method} 子集化异常 {type(exc).__name__}")
                    retry = "native-after-subset-error"
                    continue
                export.save(path, garbage=3, deflate=True, use_objstms=1, incremental=False)
            try:
                _verify_saved(edited_doc, path, page_no)
            except IntegrityFailure as exc:
                failures.append(f"{method} {exc.reason}")
            else:
                return method
        raise IntegrityFailure("两种子集化都未通过保存校验（" + "；".join(failures) + "）")
