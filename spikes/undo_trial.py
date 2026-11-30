"""阶段 0.5：同一文档上的六个动作、全部撤销和全部重做。

原生 journal 能单独记录的动作留在工作文档上。``insert_pdf()`` 在开启 journal
后不能形成撤销步骤，这一步改用整文档快照，并验证能从快照跨回 journal。
状态采集只用渲染和 DisplayList，不在工作文档上调用 ``tobytes()``。
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf
from spikes.image_trial import apply_recorded_edit
from spikes.text_trial import TrialFailure, apply_trial, iter_targets
from spikes.undo_report import pixel_delta, save_difference

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
FONT_DIR = ROOT / "assets" / "fonts"
LABELS = ("P0-TEXT", "P1-IMAGE", "P2-TURN", "P3-DROP", "P4-SHIFT")
PAGE_IDS = ("ID0", "ID1", "ID2", "ID3", "ID4")
INSERT_LABEL = "INS-PAGE"
NEIGHBOR = "NEIGHBOR"
TEXT_PAGE = 0
IMAGE_PAGE = 1
TURN_PAGE = 2
DROP_PAGE = 3


class UndoFailure(Exception):
    """撤销试验无法继续。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class PageView:
    """一页的几何、文字和 144 dpi 像素。"""

    mark: str
    mediabox: tuple[float, ...]
    cropbox: tuple[float, ...]
    rotation: int
    text: tuple[tuple[Any, ...], ...]
    size: tuple[int, int]
    pixels: bytes

    def summary(self) -> dict[str, Any]:
        return {
            "mark": self.mark,
            "mediabox": list(self.mediabox),
            "cropbox": list(self.cropbox),
            "rotation": self.rotation,
            "size": list(self.size),
        }


@dataclass
class DocView:
    """按页序排列的整份文档。"""

    pages: tuple[PageView, ...]
    journal: dict[str, Any]
    document_data: dict[str, Any]

    @property
    def marks(self) -> tuple[str, ...]:
        return tuple(page.mark for page in self.pages)

    def summary(self) -> dict[str, Any]:
        return {
            "page_count": len(self.pages),
            "marks": list(self.marks),
            "rotations": [page.rotation for page in self.pages],
            "journal": self.journal,
        }


def build_workbook() -> bytes:
    """构造五页工作样本。每页有独立文字和色块，末页带 CropBox。"""
    document = pymupdf.open()
    colors = (
        (0.85, 0.25, 0.2),
        (0.2, 0.65, 0.3),
        (0.2, 0.35, 0.85),
        (0.85, 0.6, 0.15),
        (0.55, 0.25, 0.7),
    )
    for index, label in enumerate(LABELS):
        document.new_page(width=612, height=792)
        page = document[index]
        if index == 4:
            page.set_cropbox(pymupdf.Rect(48, 36, 564, 740))
        page.draw_rect(
            pymupdf.Rect(36, 120, 160, 170), color=colors[index], fill=colors[index], width=0
        )
        page.insert_text((48, 88), label, fontname="helv", fontsize=28)
        page.insert_text((48, 640), PAGE_IDS[index], fontname="helv", fontsize=14)
        if index == TEXT_PAGE:
            page.insert_text((48, 260), NEIGHBOR, fontname="helv", fontsize=18)
        if index == IMAGE_PAGE:
            page.insert_image(
                pymupdf.Rect(200, 240, 320, 360),
                stream=_png((20, 90, 200)),
                alpha=0,
                keep_proportion=False,
            )
    data = document.tobytes()
    document.close()
    return data


def build_insert_source() -> bytes:
    """构造只含一页、标识独立的插入来源。"""
    document = pymupdf.open()
    document.new_page(width=612, height=792)
    page = document[0]
    page.draw_rect(
        pymupdf.Rect(36, 120, 180, 180), color=(0.1, 0.7, 0.7), fill=(0.1, 0.7, 0.7), width=0
    )
    page.insert_text((48, 72), INSERT_LABEL, fontname="helv", fontsize=28)
    data = document.tobytes()
    document.close()
    return data


def _document_data_fixture(workbook: bytes) -> bytes:
    with open_bytes(workbook) as document:
        document.set_metadata({"title": "FRPDF Snapshot", "author": "Synthetic"})
        document.set_toc([[1, "Text", 1], [1, "Rotation", 3]])
        document.set_page_labels(
            [{"startpage": 0, "prefix": "Section-", "firstpagenum": 1, "style": "D"}]
        )
        document.set_xml_metadata(
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>FRPDF Snapshot</dc:title></rdf:Description></rdf:RDF></x:xmpmeta>"
        )
        document.embfile_add("attachment.txt", b"FRPDF snapshot test", desc="Synthetic attachment")
        return document.tobytes()


def capture(document: pymupdf.Document) -> DocView:
    """读取当前页序下的整份状态。不序列化文档。"""
    pages = tuple(_capture_page(document[index]) for index in range(document.page_count))
    journal = {"enabled": False, "position": None, "can_do": None}
    if document.journal_is_enabled():
        position = document.journal_position()
        journal = {
            "enabled": True,
            "position": [int(position[0]), int(position[1])],
            "can_do": {key: bool(value) for key, value in document.journal_can_do().items()},
        }
    return DocView(pages, journal, _document_data(document))


def _document_data(document: pymupdf.Document) -> dict[str, Any]:
    outline = []
    for depth, title, page, dest in document.get_toc(simple=False):
        details = {
            key: list(value) if isinstance(value, pymupdf.Point) else value
            for key, value in dest.items()
            if key != "xref"
        }
        outline.append([depth, title, page, details])
    attachments = {}
    for name in sorted(document.embfile_names()):
        info = document.embfile_info(name)
        # 保存时可改用其他压缩方式，核对解码后的完整数据而非流长度。
        info.pop("length", None)
        attachments[name] = {
            "info": info,
            "sha256": hashlib.sha256(document.embfile_get(name)).hexdigest(),
        }
    return {
        "metadata": dict(document.metadata or {}),
        "xml_metadata": document.get_xml_metadata(),
        "outline": outline,
        "page_labels": document.get_page_labels(),
        "attachments": attachments,
    }


def open_bytes(data: bytes, *, journal: bool = False) -> pymupdf.Document:
    """从内存字节打开文档。需要时立即开启 journal。"""
    document = pymupdf.open(stream=data, filetype="pdf")
    if journal:
        document.journal_enable()
    return document


def run_all(out_dir: Path) -> dict[str, Any]:
    """执行原生链路、快照序列、故障注入和 tobytes 探针，并写报告。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    workbook = build_workbook()
    source = build_insert_source()
    with tempfile.TemporaryDirectory(prefix="frpdf-undo-", dir=out_dir) as folder:
        native = _native_sequence(workbook, source, Path(folder), out_dir / "images")
        snapshot = _snapshot_sequence(workbook, source, Path(folder))
        fault = _fault_injection(workbook, Path(folder))
        probe = _tobytes_probe(workbook)
        with_catalog = _native_sequence(
            _document_data_fixture(workbook),
            source,
            Path(folder) / "document-data",
            out_dir / "catalog-images",
        )
    summary = _summary(native, snapshot, fault, probe, with_catalog)
    payload = {
        "summary": summary,
        "native": native,
        "snapshot": snapshot,
        "fault": fault,
        "tobytes": probe,
        "document_snapshot": with_catalog,
    }
    from spikes.undo_report import write_report

    write_report(out_dir, summary, _sections(payload))
    (out_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload


def _native_sequence(
    workbook: bytes,
    source: bytes,
    folder: Path,
    image_dir: Path,
) -> dict[str, Any]:
    actions: list[dict[str, Any]] = []
    with open_bytes(workbook, journal=True) as document:
        states = [capture(document)]
        for operation in _NATIVE_STEPS:
            actions.append(operation(document))
            states.append(capture(document))
        inserted, final, snapshot_path = _insert_page(document, source, folder, workbook)
        actions.append(inserted)
        states.append(final)
        undo_rows = _undo_all(document, snapshot_path is not None, states, workbook, image_dir)
        redo_rows = _redo_all(document, snapshot_path, states, image_dir)
    return {
        "actions": actions,
        "undo": undo_rows,
        "redo": redo_rows,
        "states": [_public_state(item) for item in states],
    }


def _ensure_journal(document: pymupdf.Document) -> None:
    if not document.journal_is_enabled():
        document.journal_enable()


def _edit_text(document: pymupdf.Document) -> dict[str, Any]:
    _ensure_journal(document)
    before = capture(document)
    targets = iter_targets(document[TEXT_PAGE])
    target = next(
        (item for item in targets if LABELS[TEXT_PAGE] in item.text and not item.reason), None
    )
    if target is None:
        raise UndoFailure("没有找到可涂销的 P0-TEXT 段落")
    start = document.journal_position()[0]
    try:
        outcome = apply_trial(document, TEXT_PAGE, target, "short", FONT_DIR)
    except TrialFailure as exc:
        raise UndoFailure(f"文字编辑失败：{exc}") from exc
    after = capture(document)
    text = "".join(char for char, _origin, _box in after.pages[TEXT_PAGE].text)
    neighbor = _origins(before, NEIGHBOR) == _origins(after, NEIGHBOR)
    changed = document.journal_position()[0] == start + 1
    ok = (
        changed
        and LABELS[TEXT_PAGE] not in text
        and outcome.replacement in text
        and neighbor
        and after.marks[1:] == before.marks[1:]
    )
    return _action(
        "text", "涂销并写入", "journal", ok, after, "原文字未消失或邻段坐标改变" if not ok else ""
    )


def _move_image(document: pymupdf.Document) -> dict[str, Any]:
    _ensure_journal(document)
    before = document[IMAGE_PAGE].get_image_info(xrefs=True)[0]["bbox"]
    start = document.journal_position()[0]
    apply_recorded_edit(document, IMAGE_PAGE, 0, "move")
    info = document[IMAGE_PAGE].get_image_info(xrefs=True)[0]
    moved = (
        abs(info["bbox"][0] - before[0] - 60) <= 0.05
        and abs(info["bbox"][1] - before[1] - 40) <= 0.05
    )
    ok = moved and document.journal_position()[0] == start + 1
    return _action(
        "image",
        "移动图片",
        "journal",
        ok,
        capture(document),
        "" if ok else "图片没有按 60×40 pt 移动",
    )


def _rotate_page(document: pymupdf.Document) -> dict[str, Any]:
    _journal_step(document, "旋转页面", lambda: document[TURN_PAGE].set_rotation(90))
    page = document[TURN_PAGE]
    pixmap = page.get_pixmap(dpi=72, alpha=False)
    ok = (
        page.rotation == 90
        and pixmap.width > pixmap.height
        and tuple(page.mediabox)[2] < tuple(page.mediabox)[3]
    )
    return _action(
        "rotate", "旋转页面", "journal", ok, capture(document), "" if ok else "旋转值或画面方向不对"
    )


def _delete_page(document: pymupdf.Document) -> dict[str, Any]:
    _journal_step(document, "删除页面", lambda: document.delete_page(DROP_PAGE))
    view = capture(document)
    ok = view.marks == ("ID0", "ID1", "ID2", "ID4")
    return _action("delete", "删除页面", "journal", ok, view, "" if ok else "删页后的页序不对")


def _reorder_page(document: pymupdf.Document) -> dict[str, Any]:
    count = document.page_count
    _journal_step(document, "移动页面", lambda: document.move_page(count - 1, 0))
    view = capture(document)
    ok = len(view.pages) == count and view.marks == ("ID4", "ID0", "ID1", "ID2")
    return _action("reorder", "移动页面", "journal", ok, view, "" if ok else "移页后的页序不对")


_NATIVE_STEPS = (_edit_text, _move_image, _rotate_page, _delete_page, _reorder_page)


def _insert_page(
    document: pymupdf.Document,
    source: bytes,
    folder: Path,
    workbook: bytes,
) -> tuple[dict[str, Any], DocView, Path | None]:
    before = capture(document)
    failure = _try_native_insert(document, source)
    if failure is None:
        view = capture(document)
        ok = _insert_order(view)
        return (
            _action("insert", "插入页面", "journal", ok, view, "" if ok else "插入后的页序不对"),
            view,
            None,
        )
    current = capture(document)
    if not _same(before, current) or before.journal != current.journal:
        raise UndoFailure("原生插入失败后，页面状态或 journal 历史已改变")
    repro = _minimal_insert_repro()
    logger.info("insert_pdf 不能进入 journal：%s", failure)
    # 从原始整文档重放已完成的五步，只序列化这个一次性副本。
    with open_bytes(workbook, journal=True) as replay:
        for operation in _NATIVE_STEPS:
            action = operation(replay)
            if action["status"] != "pass":
                raise UndoFailure(f"重放 {action['operation']} 失败：{action['reason']}")
        if not _same(before, capture(replay)):
            raise UndoFailure("插入前重放副本与原生 S5 不一致")
        snapshot = _write_snapshot(replay, folder / "native-s5.pdf")
    after_path = folder / "native-s6.pdf"
    with open_bytes(snapshot) as edited, open_bytes(source) as incoming:
        edited.insert_pdf(incoming, from_page=0, to_page=0, start_at=2)
        after = capture(edited)
        if not _insert_order(after):
            raise UndoFailure("快照副本上的 insert_pdf 没有得到预期页序")
        _write_snapshot(edited, after_path)
    action = _action("insert", "插入页面", "snapshot", True, after, "")
    action["incompatible"] = {
        "operation": "插入页面",
        "exception": failure,
        "pymupdf": _version(),
        "repro": repro,
        "source": "操作本身。最小复现只含空白页和 insert_pdf，不经过序列化。",
    }
    with open_bytes(snapshot) as reopened:
        action["snapshot_matches_before"] = _same(before, capture(reopened))
    if not action["snapshot_matches_before"]:
        raise UndoFailure("插入前快照重开后与 S5 不一致")
    return action, after, after_path


def _try_native_insert(document: pymupdf.Document, source: bytes) -> str | None:
    start = document.journal_position()[0]
    count = document.page_count
    document.journal_start_op("插入页面")
    try:
        with pymupdf.open(stream=source, filetype="pdf") as incoming:
            document.insert_pdf(incoming, from_page=0, to_page=0, start_at=2)
    except Exception as exc:
        document.journal_stop_op()
        if document.journal_position()[0] != start:
            document.journal_undo()
        if document.page_count != count:
            raise UndoFailure("insert_pdf 失败后页数已经改变") from exc
        return f"{type(exc).__name__}: {exc}"
    document.journal_stop_op()
    if document.journal_position()[0] != start + 1:
        return "insert_pdf 没有形成单独的撤销步骤"
    return None


def _minimal_insert_repro() -> dict[str, Any]:
    document = pymupdf.open()
    document.new_page()
    source = pymupdf.open()
    source.new_page()
    document.journal_enable()
    document.journal_start_op("插入页面")
    try:
        document.insert_pdf(source, from_page=0, to_page=0, start_at=0)
        document.journal_stop_op()
        outcome = "插入形成了撤销步骤"
    except Exception as exc:
        document.journal_stop_op()
        outcome = f"{type(exc).__name__}: {exc}"
    position = list(document.journal_position())
    document.close()
    source.close()
    return {"result": outcome, "position": position, "pymupdf": _version()}


def _undo_all(
    journal_doc: pymupdf.Document,
    has_snapshot: bool,
    states: list[DocView],
    workbook: bytes,
    image_dir: Path,
) -> list[dict[str, Any]]:
    rows = []
    if has_snapshot:
        current = journal_doc
        rows.append(_match_row("撤销插入", states[-2], capture(current), image_dir, "undo-insert"))
        current_states = states[:-1]
    else:
        current = journal_doc
        current_states = states
    for index in range(len(current_states) - 1, 0, -1):
        current.journal_undo()
        rows.append(
            _match_row(
                f"撤销至 S{index - 1}",
                current_states[index - 1],
                capture(current),
                image_dir,
                f"undo-s{index - 1}",
            )
        )
    final = capture(current)
    with open_bytes(workbook) as original:
        original_view = capture(original)
    rows.append(_match_row("对照原始字节", original_view, final, image_dir, "undo-original"))
    boundary = not final.journal["can_do"]["undo"] and final.journal["position"][0] == 0
    rows.append(
        {
            "step": "撤销边界",
            "status": "pass" if boundary else "fail",
            "expected": "不能再撤销",
            "actual": str(final.journal),
            "page": None,
            "pixels": 0 if boundary else None,
            "reason": "" if boundary else "撤销后仍可继续撤销",
        }
    )
    return rows


def _redo_all(
    journal_doc: pymupdf.Document,
    snapshot_path: Path | None,
    states: list[DocView],
    image_dir: Path,
) -> list[dict[str, Any]]:
    rows = []
    limit = len(states) - (2 if snapshot_path is not None else 1)
    for index in range(limit):
        journal_doc.journal_redo()
        rows.append(
            _match_row(
                f"重做至 S{index + 1}",
                states[index + 1],
                capture(journal_doc),
                image_dir,
                f"redo-s{index + 1}",
            )
        )
    done = capture(journal_doc)
    if snapshot_path is not None:
        try:
            with open_bytes(snapshot_path.read_bytes()) as reopened:
                actual = capture(reopened)
        except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
            row = _match_row("重做插入", states[-1], done, image_dir, "redo-insert")
            row.update(status="fail", reason=f"插入后快照重开失败：{exc}", snapshot_reopened=False)
        else:
            row = _match_row("重做插入", states[-1], actual, image_dir, "redo-insert")
            row["snapshot_reopened"] = True
            if row["status"] == "pass":
                done = actual
        rows.append(row)
    boundary = not journal_doc.journal_can_do()["redo"] and _same(states[-1], done)
    rows.append(_match_row("对照首次 S6", states[-1], done, image_dir, "redo-s6"))
    rows.append(
        {
            "step": "重做边界",
            "status": "pass" if boundary else "fail",
            "expected": "不能再重做",
            "actual": str(journal_doc.journal_can_do()),
            "page": None,
            "pixels": 0 if boundary else None,
            "reason": "" if boundary else "未恢复到最终状态，或仍可继续重做",
        }
    )
    return rows


def _snapshot_sequence(workbook: bytes, source: bytes, folder: Path) -> dict[str, Any]:
    current = open_bytes(workbook)
    states = [capture(current)]
    paths = [_write_snapshot(current, folder / "snap-s0.pdf")]
    actions = []
    try:
        for function in _NATIVE_STEPS:
            action = function(current)
            actions.append(action)
            label = action["operation"]
            if action["status"] != "pass":
                raise UndoFailure(action["reason"] or f"{label} 在快照序列中没有生效")
            path = _write_snapshot(current, folder / f"snap-{label}.pdf")
            current.close()
            current = open_bytes(path)
            states.append(capture(current))
            paths.append(path)
        with pymupdf.open(stream=source, filetype="pdf") as incoming:
            current.insert_pdf(incoming, from_page=0, to_page=0, start_at=2)
        if not _insert_order(capture(current)):
            raise UndoFailure("快照序列中的插入页序不对")
        path = _write_snapshot(current, folder / "snap-insert.pdf")
        current.close()
        current = open_bytes(path)
        states.append(capture(current))
        paths.append(path)
        actions.append(_action("insert", "插入页面", "snapshot", True, states[-1], ""))
        backward = []
        forward = []
        for index in range(len(states) - 2, -1, -1):
            with open_bytes(paths[index]) as restored:
                view = capture(restored)
            backward.append(
                _match_row(f"快照退回 S{index}", states[index], view, None, f"snap-back-{index}")
            )
        for index in range(1, len(states)):
            with open_bytes(paths[index]) as restored:
                view = capture(restored)
            forward.append(
                _match_row(f"快照进到 S{index}", states[index], view, None, f"snap-forward-{index}")
            )
    finally:
        current.close()
    accepted = all(row["status"] == "pass" for row in backward + forward) and all(
        item["status"] == "pass" for item in actions
    )
    return {"actions": actions, "backward": backward, "forward": forward, "accepted": accepted}


def _fault_injection(workbook: bytes, folder: Path) -> dict[str, Any]:
    """注入一次异常，确认快照能回到操作前，并能加载操作后的成功副本。"""
    original = open_bytes(workbook)
    before = capture(original)
    before_path = _write_snapshot(original, folder / "fault-before.pdf")
    original.close()
    success = open_bytes(before_path)
    success[TURN_PAGE].set_rotation(90)
    after = capture(success)
    after_path = _write_snapshot(success, folder / "fault-after.pdf")
    success.close()
    try:
        with open_bytes(before_path) as failed:
            failed[TURN_PAGE].set_rotation(90)
            raise UndoFailure("注入故障：旋转已生效，丢弃失败副本")
    except UndoFailure as exc:
        reason = exc.reason
    with open_bytes(before_path) as restored:
        undo = _match_row("故障后加载前快照", before, capture(restored), None, "fault-before")
    with open_bytes(after_path) as redone:
        redo = _match_row("加载成功操作的后快照", after, capture(redone), None, "fault-after")
    return {
        "injected": True,
        "reason": reason,
        "undo": undo,
        "redo": redo,
        "status": "pass" if undo["status"] == "pass" and redo["status"] == "pass" else "fail",
    }


def _tobytes_probe(workbook: bytes) -> dict[str, Any]:
    """在独立副本上调用 tobytes()，观察撤销位置和内容是否一起变化。"""
    document = open_bytes(workbook, journal=True)
    document.journal_start_op("旋转页面")
    document[TURN_PAGE].set_rotation(90)
    document.journal_stop_op()
    before = capture(document)
    payload = document.tobytes()
    after_bytes = capture(document)
    document.journal_undo()
    undone = capture(document)
    document.close()
    content_same = _same(before, after_bytes)
    restored = undone.pages[TURN_PAGE].rotation == 0 and undone.journal["position"][0] == 0
    return {
        "bytes": len(payload),
        "position_before": before.journal["position"],
        "position_after_tobytes": after_bytes.journal["position"],
        "position_after_undo": undone.journal["position"],
        "content_unchanged_by_tobytes": content_same,
        "undo_restored_content": restored,
        "pymupdf": _version(),
        "note": _tobytes_note(content_same, restored, undone),
    }


def _journal_step(document: pymupdf.Document, name: str, action) -> None:
    _ensure_journal(document)
    start = document.journal_position()[0]
    document.journal_start_op(name)
    try:
        action()
    except Exception:
        document.journal_stop_op()
        if document.journal_position()[0] != start:
            document.journal_undo()
        raise
    document.journal_stop_op()
    if document.journal_position()[0] != start + 1:
        raise UndoFailure(f"{name} 没有形成单独的撤销步骤")


def _write_snapshot(document: pymupdf.Document, path: Path) -> bytes:
    """全量写入一次性副本。调用方随后关闭副本，原生 journal 工作文档不参与。"""
    expected = capture(document)
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(document.this)
    options = mu.PdfWriteOptions()
    options.do_incremental = 0
    options.do_garbage = 3
    options.do_compress = 1
    options.do_use_objstms = 1
    options.do_encrypt = mu.PDF_ENCRYPT_KEEP
    options.do_preserve_metadata = 1
    options.dont_regenerate_id = 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="snapshot-", dir=path.parent) as folder:
            pending = Path(folder) / path.name
            # 高层 save() 会先整理附件的 PageMode，在开启 journal 的副本上可能失败。
            mu.pdf_save_document(native, str(pending), options)
            data = pending.read_bytes()
            with open_bytes(data) as reopened:
                if reopened.is_repaired or not _same(expected, capture(reopened)):
                    raise UndoFailure("快照重开后，页面或文档级数据与写入前不一致")
            pending.replace(path)
    except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        raise UndoFailure(f"快照写入失败，保留最后一个已核验状态：{exc}") from exc
    return data


def _capture_page(page: pymupdf.Page) -> PageView:
    display = page.get_displaylist(annots=False)
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    extracted = pymupdf.TextPage(display.get_textpage(flags=flags)).extractRAWDICT()
    chars = []
    for block in extracted["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    chars.append(
                        (
                            char["c"],
                            tuple(round(float(value), 3) for value in char["origin"]),
                            tuple(round(float(value), 3) for value in char["bbox"]),
                        )
                    )
    text = tuple(chars)
    pixmap = page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False)
    pixels = bytes(pixmap.samples)
    mark = _page_mark(text)
    return PageView(
        mark,
        _box(page.mediabox),
        _box(page.cropbox),
        int(page.rotation),
        text,
        (pixmap.width, pixmap.height),
        pixels,
    )


def _match_row(
    step: str,
    expected: DocView,
    actual: DocView,
    image_dir: Path | None,
    stem: str,
) -> dict[str, Any]:
    page, pixels, reason, images = _difference(expected, actual, image_dir, stem)
    return {
        "step": step,
        "status": "pass" if reason == "" else "fail",
        "expected": " | ".join(expected.marks),
        "actual": " | ".join(actual.marks),
        "expected_rotations": [item.rotation for item in expected.pages],
        "actual_rotations": [item.rotation for item in actual.pages],
        "page": page,
        "pixels": pixels,
        "reason": reason,
        "document_data_matches": expected.document_data == actual.document_data,
        "journal": actual.journal,
        "images": images,
    }


def _difference(
    expected: DocView,
    actual: DocView,
    image_dir: Path | None,
    stem: str,
) -> tuple[int | None, int, str, list[str]]:
    if len(expected.pages) != len(actual.pages):
        return 0, 0, f"页数 {len(actual.pages)}，预期 {len(expected.pages)}", []
    for index, (old, new) in enumerate(zip(expected.pages, actual.pages, strict=True)):
        if (old.mediabox, old.cropbox, old.rotation, old.size) != (
            new.mediabox,
            new.cropbox,
            new.rotation,
            new.size,
        ):
            return index, 0, "页面框、CropBox、旋转或像素尺寸不同", []
        if old.text != new.text:
            return index, 0, "文字或坐标不同", []
        changed = pixel_delta(old.pixels, new.pixels)
        if changed:
            images = []
            if image_dir is not None and changed > 0:
                images = save_difference(
                    old.pixels, new.pixels, old.size, image_dir, f"{stem}-{index}"
                )
            return index, changed, "页面像素不同", images
    differences = [
        label
        for field, label in (
            ("metadata", "元数据"),
            ("xml_metadata", "XML 元数据"),
            ("outline", "书签"),
            ("page_labels", "页标签"),
            ("attachments", "附件"),
        )
        if expected.document_data[field] != actual.document_data[field]
    ]
    if differences:
        return None, 0, "文档级数据不同：" + "、".join(differences), []
    return None, 0, "", []


def _same(expected: DocView, actual: DocView) -> bool:
    return _difference(expected, actual, None, "")[2] == ""


def _insert_order(view: DocView) -> bool:
    return view.marks == ("ID4", "ID0", INSERT_LABEL, "ID1", "ID2")


def _origins(view: DocView, word: str) -> tuple:
    chars = view.pages[TEXT_PAGE].text
    text = "".join(char for char, _origin, _box in chars)
    start = text.find(word)
    if start < 0:
        return ()
    return tuple(chars[start + offset][1] for offset in range(len(word)))


def _action(
    kind: str, label: str, mechanism: str, ok: bool, view: DocView, reason: str
) -> dict[str, Any]:
    return {
        "id": kind,
        "operation": label,
        "mechanism": mechanism,
        "status": "pass" if ok else "fail",
        "reason": reason,
        "state": view.summary(),
        "journal": view.journal,
    }


def _public_state(view: DocView) -> dict[str, Any]:
    return view.summary() | {
        "pages": [page.summary() for page in view.pages],
        "document_data": view.document_data,
    }


def _tobytes_note(content_same: bool, restored: bool, undone: DocView) -> str:
    if content_same and not restored and undone.journal["position"] == [0, 1]:
        return (
            "独立副本完成旋转后调用 tobytes()，页面内容保持不变。"
            "随后 journal_undo() 把位置退回起点，但该页旋转仍是 "
            f"{undone.pages[TURN_PAGE].rotation}°，内容没有恢复。"
        )
    if content_same and restored:
        return "tobytes() 之后，撤销同时恢复了 journal 位置和页面旋转。"
    return "tobytes() 改变了工作文档在撤销前的内容。"


def _page_mark(text: tuple[tuple[Any, ...], ...]) -> str:
    raw = "".join(char for char, _origin, _box in text if not char.isspace())
    for token in (*PAGE_IDS, INSERT_LABEL):
        if token in raw:
            return token
    return raw


def _box(rect: pymupdf.Rect) -> tuple[float, ...]:
    return tuple(round(float(value), 3) for value in rect)


def _png(color: tuple[int, int, int]) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), 0)
    pixmap.set_rect(pixmap.irect, color)
    return pixmap.tobytes("png")


def _version() -> str:
    version = pymupdf.version
    if isinstance(version, tuple):
        return f"PyMuPDF {version[0]} / MuPDF {version[1]}"
    return str(version)


def _summary(
    native: dict[str, Any],
    snapshot: dict[str, Any],
    fault: dict[str, Any],
    probe: dict[str, Any],
    with_catalog: dict[str, Any],
) -> dict[str, Any]:
    actions = native["actions"]
    native_ok = [
        item["operation"]
        for item in actions
        if item["mechanism"] == "journal" and item["status"] == "pass"
    ]
    native_bad = [
        item["operation"]
        for item in actions
        if item["mechanism"] != "journal" or item["status"] != "pass"
    ]
    chain_ok = all(row["status"] == "pass" for row in native["undo"] + native["redo"]) and all(
        item["status"] == "pass" for item in actions
    )
    catalog_ok = all(
        row["status"] == "pass"
        for group in ("actions", "undo", "redo")
        for row in with_catalog[group]
    )
    accepted = chain_ok and catalog_ok and snapshot["accepted"] and fault["status"] == "pass"
    if accepted:
        conclusion = "六个动作全部撤销和重做通过，快照重开后文档级数据一致。"
    else:
        conclusion = "撤销序列未满足阶段 0.5 的页面或文档级数据一致要求。"
    return {
        "accepted": accepted,
        "native_compatible": native_ok,
        "native_other": native_bad,
        "snapshot_accepted": snapshot["accepted"],
        "document_snapshot_accepted": catalog_ok,
        "fault_status": fault["status"],
        "tobytes_note": probe["note"],
        "pymupdf": _version(),
        "conclusion": conclusion,
        "notes": [
            "工作样本五页的标识是 P0-TEXT、P1-IMAGE、P2-TURN、P3-DROP、P4-SHIFT。",
            "每页另有 ID0 至 ID4，用来在改字之后仍能认出页序。P4 使用独立 CropBox。",
            "插入来源只有一页，标识为 INS-PAGE。",
            "图片移动是未旋转页面坐标向右 60 pt、向下 40 pt。",
            "文字涂销复用 apply_trial，图片移动复用 0.4 的内容流改写。",
            "像素按 144 dpi 逐字节比较，不使用通道容差。",
            "整文档快照另验收书签、页标签、元数据和附件。重做插入时从磁盘重开 S6。",
            probe["note"],
        ],
    }


def _sections(payload: dict[str, Any]) -> list[dict[str, Any]]:
    columns = ["步骤", "结果", "预期页序", "实际页序", "首个差异页", "变化像素", "原因"]
    keys = ["step", "status", "expected", "actual", "page", "pixels", "reason"]
    action_columns = ["动作", "方式", "结果", "页序", "journal", "原因"]
    action_keys = ["operation", "mechanism", "status", "marks", "journal", "reason"]
    action_rows = []
    for item in payload["native"]["actions"]:
        action_rows.append(
            {
                "operation": item["operation"],
                "mechanism": item["mechanism"],
                "status": item["status"],
                "marks": " | ".join(item["state"]["marks"]),
                "journal": item["journal"],
                "reason": item.get("incompatible", {}).get("exception") or item["reason"],
            }
        )
    return [
        {"title": "六个动作", "columns": action_columns, "keys": action_keys, "rows": action_rows},
        {"title": "全部撤销", "columns": columns, "keys": keys, "rows": payload["native"]["undo"]},
        {"title": "全部重做", "columns": columns, "keys": keys, "rows": payload["native"]["redo"]},
        {
            "title": "带书签、页标签、元数据和附件的撤销与重做",
            "columns": [*columns, "文档级数据一致"],
            "keys": [*keys, "document_data_matches"],
            "rows": payload["document_snapshot"]["undo"] + payload["document_snapshot"]["redo"],
        },
        {
            "title": "独立快照序列",
            "columns": columns,
            "keys": keys,
            "rows": payload["snapshot"]["backward"] + payload["snapshot"]["forward"],
        },
        {
            "title": "注入故障的快照回退",
            "columns": columns,
            "keys": keys,
            "rows": [payload["fault"]["undo"], payload["fault"]["redo"]],
        },
    ]
