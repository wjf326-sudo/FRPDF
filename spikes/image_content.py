"""用 pikepdf 定位一次图片绘制，并生成替换用的新内容流。

只解析 ``page.read_contents()`` 的字节，不调用 ``clean_contents()``。
写回由调用方用 ``new_stream()`` 和 ``page.set_contents()`` 完成。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass

import pikepdf
import pymupdf
from spikes.trial_geometry import (
    IDENTITY,
    Matrix6,
    Rect,
    bounds_of,
    intersect_rects,
    map_rect,
    object_matrix,
    placement_bbox,
    unrotated_display_matrix,
)
from spikes.trial_stream import new_stream

PATH_OPS = {"m", "l", "c", "v", "y", "h", "re"}
TEXT_OPS = {"Tj", "TJ", "'", '"'}
PATH_PAINTS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
TEXT_CLIP_MODES = {4, 5, 6, 7}
_AXIS_TOLERANCE = 0.02


class StreamRefusal(Exception):
    """内容流或资源关系无法安全确认。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class XObjectRef:
    """页面资源字典中的一个 XObject。"""

    xref: int
    subtype: str


@dataclass(frozen=True)
class _Clip:
    scope: int | None
    pdf_bbox: Rect | None
    problem: str | None = None


@dataclass(frozen=True)
class _Scope:
    start: int
    outer_ctm: Matrix6


@dataclass(frozen=True)
class _Image:
    index: int
    kind: str
    name: str | None
    xref: int
    ctm: Matrix6
    scopes: tuple[_Scope, ...]
    clips: tuple[_Clip, ...]
    inline_marker: bytes = b""


@dataclass(frozen=True)
class Appearance:
    """内容流里的一次图片绘制。"""

    paint_index: int
    kind: str
    name: str | None
    xref: int
    ctm: Matrix6
    outer_ctm: Matrix6
    block: tuple[int, int] | None
    dedicated_clip: bool
    moving_clips: tuple[Rect, ...]
    fixed_clips: tuple[Rect, ...]
    clip_problem: str | None
    transform_problem: str | None
    inline_marker: bytes

    def display_bbox(self, page: pymupdf.Page) -> Rect:
        """放置边界，未旋转的可见页坐标。"""
        return placement_bbox(self.ctm, page)

    def display_clips(self, page: pymupdf.Page, *, moving: bool) -> list[Rect]:
        """把 PDF 空间的裁剪框变到未旋转可见页坐标。"""
        source = self.moving_clips if moving else self.fixed_clips
        display = unrotated_display_matrix(page)
        return [map_rect(rect, display) for rect in source]


@dataclass(frozen=True)
class StreamPlan:
    """尚未写入文档的内容流修改。"""

    data: bytes
    target: Appearance
    new_name: str | None
    drop_names: frozenset[str]
    inline_removed: bool


def load_xobjects(page: pymupdf.Page) -> dict[str, XObjectRef]:
    """读取本页可见的 XObject 资源名。"""
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(page.parent.this)
    page_obj = mu.pdf_load_object(native, page.xref)
    resources = mu.pdf_dict_gets_inheritable(page_obj, "Resources")
    if not mu.pdf_is_dict(resources):
        return {}
    xobjects = mu.pdf_dict_gets(resources, "XObject")
    if not mu.pdf_is_dict(xobjects):
        return {}
    found: dict[str, XObjectRef] = {}
    for index in range(mu.pdf_dict_len(xobjects)):
        name = mu.pdf_to_name(mu.pdf_dict_get_key(xobjects, index))
        value = mu.pdf_dict_get_val(xobjects, index)
        xref = mu.pdf_to_num(value)
        subtype = mu.pdf_to_name(mu.pdf_dict_gets(value, "Subtype"))
        if xref <= 0 or not subtype:
            raise StreamRefusal(f"无法确认资源 /{name} 的对象或类型")
        found[name] = XObjectRef(xref, subtype)
    return found


def inspect_appearances(page: pymupdf.Page) -> list[Appearance]:
    """按绘制顺序返回本页内容流中的图片，不修改文档。"""
    with pikepdf.Pdf.new() as scratch:
        try:
            instructions = list(
                pikepdf.parse_content_stream(pikepdf.Stream(scratch, page.read_contents()))
            )
        except pikepdf.PdfError as exc:
            raise StreamRefusal("内容流无法解析") from exc
        return _appearances(instructions, load_xobjects(page))


def plan_edit(
    page: pymupdf.Page,
    occurrence: int,
    action: str,
    user: Matrix6 | None,
) -> StreamPlan:
    """解析当前页并生成新内容流。不修改文档。"""
    if action in {"move", "scale"} and user is None:
        raise StreamRefusal("移动或缩放缺少页面坐标变换")
    content = page.read_contents()
    xobjects = load_xobjects(page)
    with pikepdf.Pdf.new() as scratch:
        try:
            instructions = list(pikepdf.parse_content_stream(pikepdf.Stream(scratch, content)))
        except pikepdf.PdfError as exc:
            raise StreamRefusal("内容流无法解析") from exc
        appearances = _appearances(instructions, xobjects)
        if occurrence < 0 or occurrence >= len(appearances):
            raise StreamRefusal("找不到选中的那一次图片绘制")
        target = appearances[occurrence]
        if target.clip_problem:
            raise StreamRefusal(target.clip_problem)
        if action in {"move", "scale"} and target.transform_problem:
            raise StreamRefusal(target.transform_problem)
        _reject_unsafe_image(page, target, action)
        new_name = _fresh_name(set(xobjects)) if action == "replace" else None
        rewritten = _rebuild(instructions, target, action, user, page, new_name)
        try:
            data = pikepdf.unparse_content_stream(rewritten)
        except pikepdf.PdfError as exc:
            raise StreamRefusal("新内容流无法序列化") from exc
    used = _do_names(data)
    if used is None:
        raise StreamRefusal("新内容流无法再次解析")
    scope = _scope_names(page, used)
    drop: set[str] = set()
    if target.name and target.name not in scope and action in {"delete", "replace"}:
        drop.add(target.name)
    return StreamPlan(
        data=data,
        target=target,
        new_name=new_name,
        drop_names=frozenset(drop),
        inline_removed=target.kind == "inline" and action in {"delete", "replace"},
    )


def commit_stream(page: pymupdf.Page, data: bytes) -> None:
    """在当前 journal 操作中绑定一个新建内容流。"""
    page.set_contents(new_stream(page.parent, data))


def bind_xobjects(page: pymupdf.Page, additions: dict[str, int], removals: set[str]) -> None:
    """给本页安装私有 XObject 字典后再增删名字。

    原资源字典保持不动，其他页继续引用它。
    """
    if not additions and not removals:
        return
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(page.parent.this)
    page_obj = mu.pdf_load_object(native, page.xref)
    resources = mu.pdf_dict_gets_inheritable(page_obj, "Resources")
    copied = (
        mu.pdf_copy_dict(resources) if mu.pdf_is_dict(resources) else mu.pdf_new_dict(native, 2)
    )
    current = mu.pdf_dict_gets(resources, "XObject") if mu.pdf_is_dict(resources) else mu.PdfObj()
    xobjects = mu.pdf_copy_dict(current) if mu.pdf_is_dict(current) else mu.pdf_new_dict(native, 1)
    for name in sorted(removals):
        if not mu.pdf_is_null(mu.pdf_dict_gets(xobjects, name)):
            mu.pdf_dict_dels(xobjects, name)
    for name, xref in additions.items():
        mu.pdf_dict_puts(xobjects, name, _indirect(native, xref))
    mu.pdf_dict_puts(copied, "XObject", xobjects)
    mu.pdf_dict_puts(page_obj, "Resources", copied)


def add_rgb_image(doc: pymupdf.Document, png: bytes) -> int:
    """把 PNG 加为新的 Image XObject，返回 xref。"""
    pixmap = pymupdf.Pixmap(png)
    if pixmap.alpha:
        pixmap = pymupdf.Pixmap(pixmap, 0)
    if pixmap.n != 3:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    mu = pymupdf.mupdf
    image = mu.fz_new_image_from_pixmap(pixmap.this, mu.FzImage())
    native = mu.pdf_document_from_fz_document(doc.this)
    return mu.pdf_to_num(mu.pdf_add_image(native, image))


def _indirect(native: pymupdf.mupdf.PdfDocument, xref: int) -> pymupdf.mupdf.PdfObj:
    entry = pymupdf.mupdf.ll_pdf_get_xref_entry_no_change(native.m_internal, xref)
    generation = 0 if entry.type == "o" else entry.gen
    return pymupdf.mupdf.pdf_new_indirect(native, xref, generation)


def _fresh_name(existing: set[str]) -> str:
    name = "FRPDFImg"
    while name in existing:
        name += "X"
    return name


def _appearances(
    instructions: list[pikepdf.ContentStreamInstruction | pikepdf.ContentStreamInlineImage],
    xobjects: dict[str, XObjectRef],
) -> list[Appearance]:
    scopes: list[_Scope] = []
    spans: dict[int, int] = {}
    path_crosses: set[int] = set()
    state_ctm = IDENTITY
    stack: list[tuple[Matrix6, tuple[_Clip, ...], int]] = []
    clips: tuple[_Clip, ...] = ()
    text_mode = 0
    text_clip_pending = False
    path_rect: Rect | None = None
    path_ctm = IDENTITY
    path_complex = False
    path_open = False
    clip_pending = False
    images: list[_Image] = []
    paints: list[int] = []

    def consume_path(scope: int | None) -> None:
        nonlocal path_rect, path_complex, path_open, clip_pending, clips
        if clip_pending:
            bbox = None if path_complex or path_rect is None else _pdf_rect(path_rect, path_ctm)
            problem = "无法确认裁剪路径的范围" if bbox is None else None
            clips = (*clips, _Clip(scope, bbox, problem))
        path_rect = None
        path_complex = False
        path_open = False
        clip_pending = False

    for index, instruction in enumerate(instructions):
        op = str(instruction.operator)
        scope = scopes[-1].start if scopes else None
        if op == "BI":
            raise StreamRefusal("内联图没有被完整解析")
        if op == "q":
            stack.append((state_ctm, clips, text_mode))
            scopes.append(_Scope(index, state_ctm))
            if path_open:
                path_crosses.add(index)
            continue
        if op == "Q":
            if not scopes:
                raise StreamRefusal("内容流中 Q 多于 q")
            start = scopes.pop().start
            spans[start] = index
            state_ctm, clips, text_mode = stack.pop()
            # 当前路径不属于图形状态。跨作用域的路径不能随图片一起变换。
            if path_open:
                path_crosses.add(start)
            continue
        if op == "cm":
            values = _numbers(instruction, 6)
            if values is None:
                raise StreamRefusal("cm 的操作数无法解析")
            state_ctm = Matrix6(*values) @ state_ctm
            continue
        if op == "Tr":
            values = _numbers(instruction, 1)
            if values is None or values[0] not in range(8):
                raise StreamRefusal("文字渲染模式无效，无法确认裁剪")
            text_mode = int(values[0])
            continue
        if op == "BT":
            text_clip_pending = False
            continue
        if op == "ET":
            if text_clip_pending:
                # 轮廓在 ET 时才加入裁剪，并由当前图形状态的 Q 恢复。
                clips = (*clips, _Clip(scope, None, "图片受文字裁剪，无法安全编辑"))
            text_clip_pending = False
            continue
        if op in TEXT_OPS:
            paints.append(index)
            if text_mode in TEXT_CLIP_MODES and _shows_glyphs(instruction, op):
                text_clip_pending = True
            continue
        if op in PATH_OPS:
            if op == "re" and not path_open:
                values = _numbers(instruction, 4)
                path_rect = None if values is None else _normalize_rect(*values)
                path_ctm = state_ctm
                path_complex = values is None
            else:
                path_rect = None
                path_complex = True
            path_open = True
            continue
        if op in {"W", "W*"}:
            if not path_open:
                raise StreamRefusal("裁剪操作符前面没有路径")
            clip_pending = True
            continue
        if op in PATH_PAINTS or op == "n":
            consume_path(scope)
            if op != "n":
                paints.append(index)
            continue
        if op == "sh":
            paints.append(index)
            continue
        if op == "Do":
            if not instruction.operands:
                raise StreamRefusal("Do 缺少资源名")
            name = _name(instruction.operands[0])
            info = xobjects.get(name)
            if info is None:
                raise StreamRefusal(f"无法确认资源 /{name} 的 xref")
            if info.subtype == "Image":
                images.append(
                    _Image(index, "xobject", name, info.xref, state_ctm, tuple(scopes), clips)
                )
            elif info.subtype != "Form":
                raise StreamRefusal(f"无法确认 /{name} 是图片还是 Form")
            paints.append(index)
            continue
        if op == "INLINE IMAGE":
            marker = _inline_marker(instruction)
            images.append(_Image(index, "inline", None, 0, state_ctm, tuple(scopes), clips, marker))
            paints.append(index)
            continue
    if scopes:
        raise StreamRefusal("内容流中 q 未闭合")
    return [_finish(image, spans, paints, path_crosses) for image in images]


def _shows_glyphs(instruction: pikepdf.ContentStreamInstruction, op: str) -> bool:
    operands = instruction.operands
    if op == "TJ" and len(operands) == 1 and isinstance(operands[0], pikepdf.Array):
        return any(isinstance(item, pikepdf.String) and bytes(item) for item in operands[0])
    if op != "TJ" and operands and isinstance(operands[-1], pikepdf.String):
        return bool(bytes(operands[-1]))
    raise StreamRefusal("文字绘制指令无效，无法确认裁剪")


def _finish(
    image: _Image,
    spans: dict[int, int],
    paints: list[int],
    path_crosses: set[int],
) -> Appearance:
    problem = next((clip.problem for clip in image.clips if clip.problem), None)
    clip_scopes = {clip.scope for clip in image.clips if clip.pdf_bbox is not None}
    block = None
    outer = IDENTITY
    transform_problem = None
    if problem is None:
        # 选拥有裁剪、且整个作用域只绘制这张图片的最外层 q/Q。
        for scope in image.scopes:
            start, end = scope.start, spans[scope.start]
            if start not in clip_scopes:
                continue
            if bisect_left(paints, end) - bisect_right(paints, start) != 1:
                continue
            if start in path_crosses:
                transform_problem = "专属裁剪块包含跨越 q/Q 的路径，无法安全变换"
                break
            block = (start, end)
            outer = scope.outer_ctm
            break
    moving, fixed = [], []
    for clip in image.clips:
        if clip.pdf_bbox is None:
            continue
        if block is not None and clip.scope is not None and clip.scope >= block[0]:
            moving.append(clip.pdf_bbox)
        else:
            fixed.append(clip.pdf_bbox)
    return Appearance(
        paint_index=image.index,
        kind=image.kind,
        name=image.name,
        xref=image.xref,
        ctm=image.ctm,
        outer_ctm=outer,
        block=block,
        dedicated_clip=block is not None,
        moving_clips=tuple(moving),
        fixed_clips=tuple(fixed),
        clip_problem=problem,
        transform_problem=transform_problem,
        inline_marker=image.inline_marker,
    )


def _rebuild(
    instructions: list,
    target: Appearance,
    action: str,
    user: Matrix6 | None,
    page: pymupdf.Page,
    new_name: str | None,
) -> list:
    wrapper: list | None = None
    close_at: int | None = None
    if action in {"move", "scale"}:
        if user is None:
            raise StreamRefusal("移动或缩放缺少页面坐标变换")
        if target.dedicated_clip and target.block is not None:
            matrix = object_matrix(target.outer_ctm, user, page)
            wrapper = [_command("q"), _matrix_command(matrix)]
            close_at = target.block[1]
        else:
            matrix = object_matrix(target.ctm, user, page)
            wrapper = [_command("q"), _matrix_command(matrix)]
            close_at = target.paint_index
    block_start = target.block[0] if target.block is not None else None
    output = []
    for index, instruction in enumerate(instructions):
        if action == "delete" and index == target.paint_index:
            continue
        if wrapper is not None and target.dedicated_clip and index == block_start:
            output.append(instruction)
            output.extend(wrapper)
            wrapper = None
            continue
        if index == target.paint_index and action == "replace":
            if new_name is None:
                raise StreamRefusal("替换缺少新资源名")
            output.append(_command("Do", pikepdf.Name(f"/{new_name}")))
            continue
        if wrapper is not None and close_at == target.paint_index and index == target.paint_index:
            output.extend(wrapper)
            output.append(instruction)
            output.append(_command("Q"))
            wrapper = None
            continue
        if close_at is not None and close_at == index and target.dedicated_clip:
            output.append(_command("Q"))
        output.append(instruction)
    if wrapper is not None:
        raise StreamRefusal("没有把变换写入选中的绘制指令")
    return output


def _matrix_command(matrix: Matrix6) -> pikepdf.ContentStreamInstruction:
    return _command("cm", *[float(value) for value in matrix])


def _command(op: str, *operands: object) -> pikepdf.ContentStreamInstruction:
    return pikepdf.ContentStreamInstruction(list(operands), pikepdf.Operator(op))


def _do_names(data: bytes) -> set[str] | None:
    try:
        with pikepdf.Pdf.new() as scratch:
            instructions = pikepdf.parse_content_stream(pikepdf.Stream(scratch, data))
            names = set()
            for instruction in instructions:
                if str(instruction.operator) == "Do" and instruction.operands:
                    names.add(_name(instruction.operands[0]))
            return names
    except pikepdf.PdfError:
        return None


def _scope_names(page: pymupdf.Page, page_names: set[str]) -> set[str]:
    """页面新内容流里的名字，加上会继承本页资源的 Form 仍在使用的名字。"""
    used = set(page_names)
    doc = page.parent
    try:
        mapping = load_xobjects(page)
    except StreamRefusal:
        raise
    page_resources = _indirect_number(doc, page.xref, "Resources")
    seen: set[int] = set()

    def walk(xref: int, depth: int) -> None:
        if depth > 4:
            raise StreamRefusal("无法确认嵌套 Form 的资源使用范围")
        if xref in seen:
            return
        seen.add(xref)
        if not doc.xref_is_stream(xref):
            raise StreamRefusal("Form 没有独立内容流")
        names = _do_names(doc.xref_stream(xref))
        if names is None:
            raise StreamRefusal("无法解析 Form 内容流")
        inherits = _inherits_resources(doc, xref, page_resources)
        if inherits:
            used.update(names)
            nested = mapping
        else:
            nested = _xobjects_of(doc, xref)
        for name in names:
            info = nested.get(name)
            if info is not None and info.subtype == "Form":
                walk(info.xref, depth + 1)

    for name, info in mapping.items():
        if info.subtype == "Form" and name in page_names:
            walk(info.xref, 1)
    return used


def _xobjects_of(doc: pymupdf.Document, xref: int) -> dict[str, XObjectRef]:
    kind, value = doc.xref_get_key(xref, "Resources/XObject")
    if kind != "xref":
        return {}
    container = int(value.split()[0])
    found: dict[str, XObjectRef] = {}
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(doc.this)
    dictionary = mu.pdf_load_object(native, container)
    if not mu.pdf_is_dict(dictionary):
        return found
    for index in range(mu.pdf_dict_len(dictionary)):
        name = mu.pdf_to_name(mu.pdf_dict_get_key(dictionary, index))
        item = mu.pdf_dict_get_val(dictionary, index)
        item_xref = mu.pdf_to_num(item)
        subtype = mu.pdf_to_name(mu.pdf_dict_gets(item, "Subtype"))
        if item_xref > 0 and subtype:
            found[name] = XObjectRef(item_xref, subtype)
    return found


def _inherits_resources(doc: pymupdf.Document, xref: int, page_resources: int | None) -> bool:
    kind, value = doc.xref_get_key(xref, "Resources")
    if kind == "null":
        return True
    if kind == "xref" and page_resources is not None:
        return int(value.split()[0]) == page_resources
    return False


def _indirect_number(doc: pymupdf.Document, xref: int, key: str) -> int | None:
    seen: set[int] = set()
    current = xref
    while current not in seen:
        seen.add(current)
        kind, value = doc.xref_get_key(current, key)
        if kind == "xref":
            return int(value.split()[0])
        if kind not in {"null", "dict"}:
            return None
        parent_kind, parent = doc.xref_get_key(current, "Parent")
        if parent_kind != "xref":
            return None
        current = int(parent.split()[0])
    return None


def _numbers(instruction: pikepdf.ContentStreamInstruction, count: int) -> tuple[float, ...] | None:
    if len(instruction.operands) != count:
        return None
    try:
        return tuple(float(item) for item in instruction.operands)
    except (TypeError, ValueError):
        return None


def _name(value: object) -> str:
    text = str(value)
    return text[1:] if text.startswith("/") else text


def _normalize_rect(x: float, y: float, width: float, height: float) -> Rect:
    return (min(x, x + width), min(y, y + height), max(x, x + width), max(y, y + height))


def _pdf_rect(rect: Rect, ctm: Matrix6) -> Rect | None:
    corners = [ctm.apply(x, y) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])]
    boxed = bounds_of(corners)
    for x_pos, y_pos in corners:
        on_x = min(abs(x_pos - boxed[0]), abs(x_pos - boxed[2])) <= _AXIS_TOLERANCE
        on_y = min(abs(y_pos - boxed[1]), abs(y_pos - boxed[3])) <= _AXIS_TOLERANCE
        if not on_x or not on_y:
            return None
    return boxed


def _inline_marker(instruction: pikepdf.ContentStreamInlineImage) -> bytes:
    if not instruction.operands:
        return b""
    image = instruction.operands[0]
    reader = getattr(image, "read_raw_bytes", None)
    if reader is None:
        return b""
    return bytes(reader()[:24])


def _reject_unsafe_image(page: pymupdf.Page, target: Appearance, action: str) -> None:
    if target.kind != "xobject":
        return
    doc = page.parent
    mask = doc.xref_get_key(target.xref, "ImageMask")
    if mask[1] == "true":
        raise StreamRefusal("图像遮罩不能按普通图片编辑")
    if action == "replace" and doc.xref_get_key(target.xref, "SMask")[0] == "xref":
        raise StreamRefusal("图片带有软遮罩，替换会丢失遮罩")


def visible_rect(appearance: Appearance, page: pymupdf.Page, user: Matrix6 | None) -> Rect | None:
    """编辑后仍应被画出来的区域。``user`` 只作用于专属裁剪和图片。"""
    if user is None:
        image = appearance.display_bbox(page)
        moving = appearance.display_clips(page, moving=True)
    else:
        image = map_rect(appearance.display_bbox(page), user)
        moving = [map_rect(rect, user) for rect in appearance.display_clips(page, moving=True)]
    fixed = appearance.display_clips(page, moving=False)
    clips = moving + fixed
    if not clips:
        return image
    return intersect_rects([image, *clips])
