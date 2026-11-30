"""阶段 0 的逐字字体匹配，保留来源供差异分析。"""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pymupdf
from fontTools.ttLib import TTCollection, TTFont, TTLibError
from scripts.noto_cff import normalize_noto


@dataclass(frozen=True)
class Face:
    font: pymupdf.Font
    source: str
    resource: str | None
    char: str


def _key(name: str) -> str:
    try:
        name = name.encode("latin1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return re.sub(r"[\s,_-]", "", re.sub(r"^[A-Z]{6}\+", "", name)).casefold()


_BASE14 = {_key(name): name for name in pymupdf.Base14_fontnames}
_BASE14["nimbussansregular"] = "Helvetica"
_SYSTEM = {
    "simsun": ("simsun.ttc", 0),
    "宋体": ("simsun.ttc", 0),
    "nsimsun": ("simsun.ttc", 1),
    "仿宋": ("simfang.ttf", 0),
    "fangsong": ("simfang.ttf", 0),
    "fangsonggb2312": ("simfang.ttf", 0),
    "kaiti": ("simkai.ttf", 0),
    "kaitigb2312": ("simkai.ttf", 0),
    "楷体": ("simkai.ttf", 0),
    "simhei": ("simhei.ttf", 0),
    "黑体": ("simhei.ttf", 0),
    "microsoftyahei": ("msyh.ttc", 0),
    "微软雅黑": ("msyh.ttc", 0),
    "microsoftyaheibold": ("msyhbd.ttc", 0),
    "arialmt": ("arial.ttf", 0),
    "arial": ("arial.ttf", 0),
    "arialboldmt": ("arialbd.ttf", 0),
    "timesnewromanpsmt": ("times.ttf", 0),
    "timesnewromanpsboldmt": ("timesbd.ttf", 0),
    "calibri": ("calibri.ttf", 0),
    "calibribold": ("calibrib.ttf", 0),
}


def _permitted(tt: TTFont) -> bool:
    # 试验输出会子集化，排除受限、禁止子集化和仅位图嵌入。
    return "OS/2" in tt and not tt["OS/2"].fsType & 0x0302


@lru_cache(maxsize=24)
def _font_file(path: Path, index: int = 0) -> pymupdf.Font | None:
    if not path.is_file():
        return None
    with TTFont(path, fontNumber=index, lazy=True) as tt:
        if not _permitted(tt):
            return None
        if path.suffix.lower() == ".ttc":
            buffer = io.BytesIO()
            tt.save(buffer)
            return pymupdf.Font(fontbuffer=buffer.getvalue())
    if path.suffix.lower() == ".otf" and path.stem.startswith(("NotoSansSC-", "NotoSerifSC-")):
        return pymupdf.Font(fontbuffer=normalize_noto(path.read_bytes()))
    return pymupdf.Font(fontfile=str(path))


@lru_cache(maxsize=20)
def _embedded(data: bytes) -> pymupdf.Font | None:
    try:
        with TTFont(io.BytesIO(data), lazy=True) as tt:
            if not _permitted(tt):
                return None
        font = pymupdf.Font(fontbuffer=data)
        return font if font.is_writable else None
    except (TTLibError, RuntimeError, ValueError):
        return None


@lru_cache(maxsize=24)
def _builtin(name: str) -> pymupdf.Font:
    return pymupdf.Font(name)


def _face_names(font: TTFont) -> set[str]:
    names = font["name"]
    result = {_key(record.toUnicode()) for record in names.names if record.nameID in (4, 6)}
    family = names.getDebugName(16) or names.getDebugName(1)
    style = names.getDebugName(17) or names.getDebugName(2)
    if family and style:
        result.add(_key(family + style))
        if style.casefold() in ("normal", "regular", "book", "roman"):
            result.add(_key(family))
    return result


@lru_cache(maxsize=2)
def _installed_faces(folders: tuple[Path, ...]) -> dict[str, tuple[Path, int]]:
    """按字体内部族名及 PostScript 名识别文件名不同的已安装字体。"""
    found = {}
    for folder in folders:
        try:
            paths = sorted(folder.iterdir())
        except OSError:
            continue
        for path in paths:
            try:
                suffix = path.suffix.casefold()
                if suffix in (".ttc", ".otc"):
                    with TTCollection(path, lazy=True) as collection:
                        for index, face in enumerate(collection.fonts):
                            found.update(dict.fromkeys(_face_names(face), (path, index)))
                elif suffix in (".ttf", ".otf"):
                    with TTFont(path, lazy=True) as face:
                        found.update(dict.fromkeys(_face_names(face), (path, 0)))
            except (OSError, TTLibError, UnicodeError, KeyError):
                continue
    return found


def _windows_match(name: str) -> pymupdf.Font | None:
    system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    if name in _SYSTEM:
        filename, index = _SYSTEM[name]
        if font := _font_file(system / filename, index):
            return font
    folders = (system,)
    if user := os.environ.get("LOCALAPPDATA"):
        folders += (Path(user) / "Microsoft/Windows/Fonts",)
    entry = _installed_faces(folders).get(name)
    return _font_file(*entry) if entry else None


@lru_cache(maxsize=64)
def _candidates(
    page: pymupdf.Page, font_name: str
) -> tuple[tuple[pymupdf.Font, str, str | None], ...]:
    name = _key(font_name)
    options: list[tuple[pymupdf.Font, str, str | None]] = []
    if name in _BASE14:
        base = _BASE14[name]
        options.append((_builtin(base), f"内置 {base}", None))
    for item in page.get_fonts(full=True):
        xref, _, _, original, resource, encoding = item[:6]
        if _key(original) != name:
            continue
        if resource in ("china-ss", "china-s", "china-t", "china-ts") and encoding.startswith(
            "Uni"
        ):
            options.append((_builtin(resource), f"内置 {resource}", resource))
            break
        if name == "stsonglight" and encoding in ("UniGB-UCS2-H", "UniGB-UTF16-H"):
            options.append((_builtin("china-ss"), "原页 STSong-Light 资源", "china-ss"))
            break
        if xref:
            data = page.parent.extract_font(xref)[3]
            font = _embedded(data) if data else None
            if font:
                options.append((font, f"内嵌 {font.name}", None))
                break
    if (
        os.name == "nt"
        and not name.startswith(("notosanssc", "notoserifsc"))
        and name not in _BASE14
    ):
        font = _windows_match(name)
        if font:
            options.append((font, f"系统 {font.name}", None))
    return tuple(options)


def _fallback(font_name: str, font_dir: Path) -> Path:
    name = _key(font_name)
    serif = any(token in name for token in ("serif", "song", "times", "宋", "kaiti", "楷"))
    kind = "Serif" if serif else "Sans"
    weight = "Bold" if "bold" in name else "Regular"
    return font_dir / f"Noto{kind}SC-{weight}.otf"


def resolve_char(page: pymupdf.Page, font_name: str, char: str, font_dir: Path) -> Face:
    """按 PDF 字体、可嵌入的系统字体及自带 Noto 的覆盖范围选择一个字面。"""
    for font, source, resource in _candidates(page, font_name):
        if font.has_glyph(ord(char)):
            return Face(font, source, resource, char)
    path = _fallback(font_name, font_dir)
    font = _font_file(path)
    if font and font.has_glyph(ord(char)):
        return Face(font, f"内置文件 {path.stem}", None, char)
    raise ValueError("缺少可嵌入字形")
