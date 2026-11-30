"""用短暂的标记跨越 MuPDF 涂销过滤器，仅修复幸存文字的描边状态。"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from functools import lru_cache
from math import isclose

import pikepdf
import pymupdf as pdf

from frpdf.core._text_stream import isolate_page_contents, new_stream, protect_page_resources

SHOW = {"Tj", "TJ", "'", '"'}
STROKES = {1, 2}
CLIPS = {4, 5, 6, 7}
TRACKED_MODES = STROKES | CLIPS
# 仅改变几何、直接颜色或绘制路径的操作不查找 XObject、字体、图案等资源名称。
VECTOR_OPERATORS = frozenset(
    "q Q cm w J j M d ri i g G rg RG k K m l c v y h re S s f F f* B B* b b* n W W*".split()
)
SCALARS = {"LW": "w", "ML": "M", "LC": "J", "LJ": "j"}
PARAMS = ("w", "M", "J", "j", "d")
type Operand = float | int | tuple[tuple[float, ...], float]
type Extended = tuple[tuple[str, tuple[tuple[str, Operand], ...]], ...]


@dataclass
class State:
    pen: dict[str, Operand] = field(
        default_factory=lambda: {"w": 1, "M": 10, "J": 0, "j": 0, "d": ((), 0)}
    )
    mode: int = 0
    ctm: pdf.Matrix = field(default_factory=lambda: pdf.Matrix(1, 1))


class UnsupportedStroke(ValueError):
    """无法无歧义跟踪此页的文字描边。"""


def _ext_states(resources: pdf.mupdf.PdfObj) -> Extended:
    mu = pdf.mupdf
    states = mu.pdf_dict_gets(resources, "ExtGState")
    result = []
    for idx in range(mu.pdf_dict_len(states)):
        name = "/" + mu.pdf_to_name(mu.pdf_dict_get_key(states, idx))
        entry = mu.pdf_dict_get_val(states, idx)
        values: dict[str, Operand] = {}
        for key, op in SCALARS.items():
            item = mu.pdf_dict_gets(entry, key)
            if mu.pdf_is_number(item):
                values[op] = mu.pdf_to_real(item) if op in ("M", "w") else mu.pdf_to_int(item)
        dash = mu.pdf_dict_gets(entry, "D")
        if mu.pdf_is_array(dash):
            arr = mu.pdf_array_get(dash, 0)
            pattern = tuple(
                mu.pdf_to_real(mu.pdf_array_get(arr, n)) for n in range(mu.pdf_array_len(arr))
            )
            values["d"] = (pattern, mu.pdf_to_real(mu.pdf_array_get(dash, 1)))
        result.append((name, tuple(values.items())))
    return tuple(result)


def _walk(
    instructions: list, extended: Extended, initial: State | None = None
) -> Iterator[tuple[pikepdf.ContentStreamInstruction, str, State]]:
    # PDF 字体渲染模式与画笔状态同属 q/Q 图形栈，跨 BT/ET 延续。
    stack = [replace(initial, pen=initial.pen.copy()) if initial is not None else State()]
    ext = dict(extended)
    for item in instructions:
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            raise UnsupportedStroke("含内联图片的描边内容流暂不支持改写")
        op = str(item.operator)
        s = stack[-1]
        if op == "q":
            stack.append(replace(s, pen=s.pen.copy()))
        elif op == "Q":
            if len(stack) == 1:
                raise UnsupportedStroke("不匹配的 Q")
            stack.pop()
        elif op == "gs":
            name = str(item.operands[0])
            if name not in ext:
                raise UnsupportedStroke("未知图形状态资源")
            s.pen.update(ext[name])
        elif op == "Tr":
            s.mode = int(item.operands[0])
        elif op in ("w", "M", "J", "j"):
            s.pen[op] = float(item.operands[0]) if op in ("w", "M") else int(item.operands[0])
        elif op == "d":
            array, phase = item.operands
            s.pen[op] = (tuple(float(v) for v in array), float(phase))
        elif op == "cm":
            s.ctm = pdf.Matrix(*map(float, item.operands)) * s.ctm
        yield item, op, s
    if len(stack) != 1:
        raise UnsupportedStroke("不匹配的 q")


@dataclass
class Plan:
    stream: bytes
    labels: dict[str, State]


@lru_cache(maxsize=16)
def _mark(data: bytes, extended: Extended) -> Plan | None:
    return _mark_from(data, extended, State())


def _mark_from(data: bytes, extended: Extended, initial: State) -> Plan | None:
    with pikepdf.new() as parser:
        instructions = pikepdf.parse_content_stream(parser.make_stream(data))
        if any(isinstance(i, pikepdf.ContentStreamInlineImage) for i in instructions):
            # BI…EI 不改变图形状态。只检查其余操作，原始图像字节仍交给原生涂销。
            operators = [
                i for i in instructions if not isinstance(i, pikepdf.ContentStreamInlineImage)
            ]
            for _, op, state in _walk(operators, extended, initial):
                if op in SHOW and state.mode not in (0, 3):
                    raise UnsupportedStroke("含内联图片及描边或裁剪文字，暂不支持改写")
            return None
        prefix = "/FRPDFStroke" + uuid.uuid4().hex
        labels: dict[str, State] = {}
        out = []
        for item, op, s in _walk(instructions, extended, initial):
            if op in ("BDC", "BMC") and str(item.operands[0]).startswith(prefix):
                raise UnsupportedStroke("原文含相同标记")
            if op in SHOW and s.mode in CLIPS:
                raise UnsupportedStroke("描字路径参与裁剪，暂不支持涂销")
            if op in SHOW and s.mode in STROKES:
                label = prefix + "_" + str(len(labels))
                labels[label] = replace(s, pen=s.pen.copy())
                out.extend(
                    [
                        ([pikepdf.Name(label)], pikepdf.Operator("BMC")),
                        item,
                        ([], pikepdf.Operator("EMC")),
                    ]
                )
            else:
                out.append(item)
        return Plan(pikepdf.unparse_content_stream(out), labels) if labels else None


def _setting(op: str, value: Operand) -> tuple[list, pikepdf.Operator]:
    if isinstance(value, tuple):
        dash, phase = value
        return [pikepdf.Array(dash), phase], pikepdf.Operator(op)
    return [value], pikepdf.Operator(op)


def _restore(
    data: bytes, labels: dict[str, State], extended: Extended, initial: State | None = None
) -> bytes:
    with pikepdf.new() as parser:
        instructions = pikepdf.parse_content_stream(parser.make_stream(data))
        stack: list[State | None] = []
        active: State | None = None
        out = []
        for item, op, s in _walk(instructions, extended, initial):
            if op in ("BMC", "BDC"):
                marker = labels.get(str(item.operands[0]))
                stack.append(marker)
                if marker is not None:
                    active = marker
                    continue
            elif op == "EMC":
                if not stack:
                    raise UnsupportedStroke("不匹配的 EMC")
                if stack.pop() is not None:
                    active = None
                    continue
            elif op in SHOW and s.mode in STROKES and active is None:
                raise UnsupportedStroke("无法确认幸存描边文字的原始画笔")
            elif op in SHOW and active is not None:
                # 平移不改变笔宽；若过滤器把缩放并入文字矩阵，拒绝猜测画笔比例。
                if s.mode != active.mode or not all(
                    isclose(a, b, rel_tol=1e-6, abs_tol=1e-7)
                    for a, b in zip(tuple(active.ctm)[:4], tuple(s.ctm)[:4], strict=True)
                ):
                    raise UnsupportedStroke("涂销改变了描边文字的模式或线性变换")
                changed = [key for key in PARAMS if active.pen[key] != s.pen[key]]
                out.extend(_setting(key, active.pen[key]) for key in changed)
                out.append(item)
                out.extend(_setting(key, s.pen[key]) for key in changed)
                continue
            out.append(item)
        if stack:
            raise UnsupportedStroke("未闭合的内容标记")
        return pikepdf.unparse_content_stream(out)


@lru_cache(maxsize=32)
def _sets_stroke_or_clip(data: bytes) -> bool:
    if b"Tr" not in data:
        return False
    with pikepdf.new() as parser:
        instructions = pikepdf.parse_content_stream(parser.make_stream(data), operators="Tr")
        return any(int(item.operands[0]) in TRACKED_MODES for item in instructions)


def _may_have_stroked_forms(page: pdf.Page, data: bytes) -> bool:
    if b"Do" not in data:
        return False
    forms = page.get_xobjects()
    return bool(forms) and (
        _sets_stroke_or_clip(data)
        or any(_sets_stroke_or_clip(page.parent.xref_stream(x)) for x in {f[0] for f in forms})
    )


@dataclass
class _Scope:
    stream: bytes
    resources: pdf.mupdf.PdfObj


class _FormTree:
    """按实际 Do 调用遍历，以独立资源和新 Form 表达被修改的那一次调用。"""

    def __init__(self, doc: pdf.Document, labels: dict[str, State], restoring: bool) -> None:
        self.doc = doc
        self.native = pdf.mupdf.pdf_document_from_fz_document(doc.this)
        self.labels = labels
        self.restoring = restoring

    def _child(
        self,
        ref: pdf.mupdf.PdfObj,
        caller: State,
        ancestors: frozenset[int],
    ) -> pdf.mupdf.PdfObj | None:
        mu = pdf.mupdf
        if mu.pdf_to_name(mu.pdf_dict_gets(ref, "Subtype")) != "Form":
            return None
        xref = mu.pdf_to_num(ref)
        if not xref or xref in ancestors or len(ancestors) >= 64:
            raise UnsupportedStroke("Form 引用循环或嵌套过深")
        child_resources = mu.pdf_dict_gets(ref, "Resources")
        if not mu.pdf_is_dict(child_resources):
            with pikepdf.new() as parser:
                ops = pikepdf.parse_content_stream(parser.make_stream(self.doc.xref_stream(xref)))
                if all(str(item.operator) in VECTOR_OPERATORS for item in ops):
                    return None
            # 为同一资源名的不同调用分配私有对象后，缺资源的子 Form 还会向外查找。
            # 无法证明继承对象名仍绑定到同一实例时，保留重试前的原内容。
            raise UnsupportedStroke("Form 缺少独立资源字典，无法安全重绑定继承资源")
        matrix = mu.pdf_dict_gets(ref, "Matrix")
        start = caller
        if not mu.pdf_is_null(matrix):
            if mu.pdf_array_len(matrix) != 6:
                raise UnsupportedStroke("Form 变换矩阵无效")
            transform = pdf.Matrix(*(mu.pdf_to_real(mu.pdf_array_get(matrix, i)) for i in range(6)))
            start = replace(caller, ctm=transform * caller.ctm)
        rewritten = self.scope(
            self.doc.xref_stream(xref), child_resources, start, ancestors | {xref}
        )
        if rewritten is None:
            return None
        clone = mu.pdf_copy_dict(ref)
        mu.pdf_dict_puts(clone, "Resources", rewritten.resources)
        buf = mu.fz_new_buffer_from_copied_data(rewritten.stream)
        return mu.pdf_add_stream(self.native, buf, clone, 0)

    def scope(
        self, data: bytes, resources: pdf.mupdf.PdfObj, initial: State, ancestors: frozenset[int]
    ) -> _Scope | None:
        mu = pdf.mupdf
        ext = _ext_states(resources)
        changed = False
        if self.restoring:
            if b"FRPDFStroke" in data:
                data = _restore(data, self.labels, ext, initial)
                changed = True
            elif _sets_stroke_or_clip(data) or initial.mode in TRACKED_MODES:
                if _mark_from(data, ext, initial) is not None:
                    raise UnsupportedStroke("无法确认幸存 Form 描边文字的标记")
        elif b"Tr" in data or initial.mode in TRACKED_MODES:
            plan = _mark_from(data, ext, initial)
            if plan:
                data = plan.stream
                self.labels.update(plan.labels)
                changed = True
        if b"Do" not in data:
            return _Scope(data, resources) if changed else None
        xobjects = mu.pdf_dict_gets(resources, "XObject")
        with pikepdf.new() as parser:
            instructions = pikepdf.parse_content_stream(parser.make_stream(data))
            # 内联图片不改变调用处状态，保留原始指令序列中的索引。
            ops = [i for i in instructions if not isinstance(i, pikepdf.ContentStreamInlineImage)]
            changes: dict[str, list[tuple[int, pdf.mupdf.PdfObj | None]]] = {}
            for pos, (item, op, state) in enumerate(_walk(ops, ext, initial)):
                if op == "Do":
                    name = str(item.operands[0])[1:]
                    ref = mu.pdf_dict_gets(xobjects, name)
                    clone = self._child(ref, state, ancestors)
                    changes.setdefault(name, []).append((pos, clone))
            if not any(clone is not None for uses in changes.values() for _, clone in uses):
                return _Scope(data, resources) if changed else None
            if len(ops) != len(instructions):
                raise UnsupportedStroke("含内联图片且需改写 Form 调用的内容流")
            private_xobjects = mu.pdf_copy_dict(xobjects)
            private_resources = mu.pdf_copy_dict(resources)
            renamed = False
            for name, uses in changes.items():
                # 单次使用仅更换资源绑定。反复调用时为各变体分配别名。
                keep = any(clone is None for _, clone in uses)
                for pos, clone in uses:
                    if clone is None:
                        continue
                    alias = name
                    if keep:
                        alias = f"FRPDFForm{mu.pdf_to_num(clone)}"
                        while not mu.pdf_is_null(mu.pdf_dict_gets(private_xobjects, alias)):
                            alias += "_"
                        instructions[pos] = ([pikepdf.Name("/" + alias)], pikepdf.Operator("Do"))
                        renamed = True
                    mu.pdf_dict_puts(private_xobjects, alias, clone)
                    keep = True
            mu.pdf_dict_puts(private_resources, "XObject", private_xobjects)
            if renamed:
                data = pikepdf.unparse_content_stream(instructions)
            return _Scope(data, private_resources)


def _rewrite_forms(page: pdf.Page, labels: dict[str, State], restoring: bool) -> None:
    try:
        tree = _FormTree(page.parent, labels, restoring)
        mu = pdf.mupdf
        pd = mu.pdf_load_object(tree.native, page.xref)
        resources = mu.pdf_dict_gets_inheritable(pd, "Resources")
        scope = tree.scope(page.read_contents(), resources, State(), frozenset())
        if scope:
            mu.pdf_dict_puts(pd, "Resources", scope.resources)
            page.set_contents(new_stream(page.parent, scope.stream))
    except pikepdf.PdfError as exc:
        raise UnsupportedStroke("无法解析 Form 描边内容") from exc


def apply_text_redactions(page: pdf.Page) -> bool:
    """调用原生涂销，恢复页面和嵌套 Form 中幸存文字的描边。"""
    if not any(page.annots(types=[pdf.PDF_ANNOT_REDACT]) or []):
        return False
    data = page.read_contents()
    native = pdf.mupdf.pdf_document_from_fz_document(page.parent.this)
    page_dict = pdf.mupdf.pdf_load_object(native, page.xref)
    resources = pdf.mupdf.pdf_dict_gets_inheritable(page_dict, "Resources")
    form_labels = {}
    plan = None
    if _may_have_stroked_forms(page, data):
        _rewrite_forms(page, form_labels, restoring=False)
    elif b"Tr" in data:
        try:
            plan = _mark(data, _ext_states(resources))
        except pikepdf.PdfError as exc:
            raise UnsupportedStroke("无法解析描边内容流") from exc
    if plan is not None:
        page.set_contents(new_stream(page.parent, plan.stream))
    elif not form_labels:
        isolate_page_contents(page)
    protect_page_resources(
        page, "XObject", "Font", "ExtGState", "ColorSpace", "Pattern", "Shading", "Properties"
    )
    applied = page.apply_redactions(
        images=pdf.PDF_REDACT_IMAGE_NONE,
        graphics=pdf.PDF_REDACT_LINE_ART_NONE,
        text=pdf.PDF_REDACT_TEXT_REMOVE,
    )
    if form_labels:
        _rewrite_forms(page, form_labels, restoring=True)
    elif plan is not None:
        current = pdf.mupdf.pdf_dict_gets_inheritable(page_dict, "Resources")
        repaired = _restore(page.read_contents(), plan.labels, _ext_states(current))
        page.set_contents(new_stream(page.parent, repaired))
    return applied
