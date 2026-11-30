"""Resolve embeddable font faces and share their bytes with layout clients."""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from itertools import groupby
from pathlib import Path
from struct import error as StructError
from tempfile import NamedTemporaryFile

import pymupdf
from fontTools import subset
from fontTools.ttLib import TTCollection, TTFont, TTLibError

from frpdf.core.document import PdfDocument
from frpdf.platform.fonts import FONT_SUFFIXES, installed_font_paths
from frpdf.platform.paths import app_data_directory
from frpdf.resources import resource_file

logger = logging.getLogger(__name__)

_COLLECTIONS = {".ttc", ".otc"}
_COMPACT_MIN_BYTES = 1024 * 1024
_EDITOR_LATIN = frozenset(range(32, 127)) | {0xA0}
_BUNDLED = tuple(
    f"Noto{family}SC-{style}" for family in ("Sans", "Serif") for style in ("Regular", "Bold")
)
_ALIASES = (
    ("simsun", "宋体", "stsong", "stsonglight", "songti"),
    ("nsimsun", "新宋体"),
    ("simhei", "黑体", "stheiti", "heiti"),
    ("microsoftyahei", "微软雅黑", "msyh"),
    ("kaiti", "楷体", "kaitigb2312", "simkai"),
    ("fangsong", "仿宋", "fangsonggb2312", "simfang"),
    ("arial", "arialmt", "helvetica", "nimbussans", "nimbussansregular"),
    ("timesnewroman", "timesnewromanpsmt", "timesroman", "times", "nimbusroman"),
    ("couriernew", "couriernewpsmt", "courier", "nimbusmono"),
)
_ALIAS_KEYS = {alias: group[0] for group in _ALIASES for alias in group}
_FONT_ERRORS = (
    TTLibError,
    ValueError,
    RuntimeError,
    OSError,
    KeyError,
    IndexError,
    AssertionError,
    StructError,
    pymupdf.mupdf.FzErrorBase,
)
_INDEX_VERSION = 1


class FontResolutionError(ValueError):
    """The requested text cannot safely be written with the available fonts."""


@dataclass(frozen=True, slots=True)
class FontRequest:
    """Preferred PDF font name and text style, with an optional exact font xref."""

    name: str = ""
    bold: bool = False
    italic: bool = False
    font_xref: int | None = None


@dataclass(frozen=True, slots=True)
class FontFace:
    """An embeddable face with identical bytes for PyMuPDF and the editor preview."""

    family: str
    name: str
    qt_family: str
    source: str
    fs_type: int
    weight: int
    italic: bool
    fingerprint: str
    data: bytes = field(repr=False, compare=False)
    _coverage: frozenset[int] = field(repr=False, compare=False)

    @property
    def bold(self) -> bool:
        """Whether this is a physical bold face."""
        return self.weight >= 600

    def mupdf_font(self) -> pymupdf.Font:
        """Create a MuPDF font in the caller's thread from the same preview bytes."""
        return pymupdf.Font(fontbuffer=self.data)


@dataclass(frozen=True, slots=True)
class FontRun:
    """Consecutive text sharing one physical face and the same synthetic styling."""

    text: str
    face: FontFace
    synthetic_bold: bool = False
    synthetic_italic: bool = False


@dataclass(frozen=True, slots=True)
class _FaceInfo:
    family: str
    name: str
    keys: tuple[str, ...]
    weight: int
    italic: bool
    fs_type: int
    category: str

    @classmethod
    def from_cache(cls, values: dict[str, object]) -> _FaceInfo:
        info = cls(**values)
        if (
            not isinstance(info.weight, int)
            or not isinstance(info.fs_type, int)
            or not isinstance(info.italic, bool)
            or not isinstance(info.family, str)
            or not isinstance(info.name, str)
            or info.category not in ("sans", "serif", "mono")
            or not isinstance(info.keys, list)
            or any(not isinstance(key, str) for key in info.keys)
        ):
            raise ValueError("字体缓存记录无效")
        return cls(**(values | {"keys": tuple(info.keys)}))


def _key(name: str) -> str:
    try:
        name = name.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    normal = unicodedata.normalize("NFKC", name).casefold()
    return "".join(char for char in normal if char.isalnum())


def _family_key(name: str) -> str:
    key = _key(name)
    if key in _ALIAS_KEYS:
        return _ALIAS_KEYS[key]
    base = re.sub(r"(?:mt|psmt)$", "", key)
    base = re.sub(r"(?:bolditalic|boldoblique|regular|medium|italic|oblique|bold)$", "", base)
    return _ALIAS_KEYS.get(base, base)


def _category(name: str) -> str:
    key = _family_key(name)
    if any(token in key for token in ("courier", "mono", "等宽", "consolas")):
        return "mono"
    serif = ("serif", "simsun", "song", "times", "宋", "kai", "楷", "cambria")
    if any(token in key for token in serif):
        return "serif"
    return "sans"


def _allowed(fs_type: int) -> bool:
    # Editable embedding and installable embedding may be used in newly editable text.
    # The save pipeline subsets fonts, so select another candidate for no-subset faces.
    return fs_type >= 0 and not fs_type & 0x0300 and (fs_type & 0x000F) in (0, 8)


def _info(font: TTFont) -> _FaceInfo:
    names = font["name"]
    family = names.getDebugName(16) or names.getDebugName(1) or ""
    full_name = names.getDebugName(4) or family
    keys = {_family_key(family), _key(full_name)}
    for record in names.names:
        if record.nameID in (1, 4, 6, 16, 21):
            name = record.toUnicode(errors="replace")
            keys.update((_key(name), _family_key(name)))
    os2 = font["OS/2"] if "OS/2" in font else None
    post = font["post"] if "post" in font else None
    weight = int(os2.usWeightClass) if os2 else 400
    italic = bool((os2 and os2.fsSelection & 0x0201) or (post and post.italicAngle))
    category = "mono" if post and post.isFixedPitch else _category(family)
    if category == "sans" and os2 and os2.panose.bSerifStyle in range(2, 11):
        category = "serif"
    return _FaceInfo(
        family,
        full_name,
        tuple(sorted(keys - {""})),
        weight,
        italic,
        int(os2.fsType) if os2 else -1,
        category,
    )


def _inspect_path(path: Path) -> tuple[_FaceInfo, ...]:
    try:
        if path.suffix.casefold() in _COLLECTIONS:
            with TTCollection(path, lazy=True) as collection:
                return tuple(_info(font) for font in collection.fonts)
        with TTFont(path, lazy=True) as font:
            return (_info(font),)
    except _FONT_ERRORS:
        logger.debug("无法读取字体索引 %s", path, exc_info=True)
        return ()


class _FontIndex:
    def __init__(self, paths: tuple[Path, ...] | None, cache_path: Path | None) -> None:
        self.paths = paths
        self.cache_path = cache_path
        self.entries: dict[str, tuple[int, int, tuple[_FaceInfo, ...]]] | None = None

    def _load(self) -> dict[str, tuple[int, int, tuple[_FaceInfo, ...]]]:
        if self.cache_path is None:
            return {}
        try:
            index = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if index["version"] == _INDEX_VERSION:
                return {
                    key: (mtime, size, tuple(_FaceInfo.from_cache(entry) for entry in faces))
                    for key, (mtime, size, faces) in index["files"].items()
                }
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return {}

    def _save(self) -> None:
        if self.cache_path is None or self.entries is None:
            return
        temporary_path = None
        index = {
            "version": _INDEX_VERSION,
            "files": {
                key: (mtime, size, [asdict(face) for face in faces])
                for key, (mtime, size, faces) in self.entries.items()
            },
        }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.cache_path.parent, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(index, temporary, ensure_ascii=False, separators=(",", ":"))
            temporary_path.replace(self.cache_path)
        except OSError:
            logger.debug("无法写入系统字体索引缓存", exc_info=True)
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.debug("无法清理临时系统字体索引", exc_info=True)

    def candidates(self) -> list[tuple[Path, int, int, int, _FaceInfo]]:
        if self.paths is None:
            self.paths = installed_font_paths()
        if not self.paths:
            return []
        old = self.entries if self.entries is not None else self._load()
        current = {}
        faces = []
        for path in self.paths:
            if path.suffix.casefold() not in FONT_SUFFIXES:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            key = os.path.normcase(str(path.absolute()))
            stamp = (stat.st_mtime_ns, stat.st_size)
            cached = old.get(key)
            if cached is None or cached[:2] != stamp:
                cached = (*stamp, _inspect_path(path))
            current[key] = cached
            faces.extend(
                (path, index, *stamp, info)
                for index, info in enumerate(cached[2])
                if _allowed(info.fs_type)
            )
        self.entries = current
        if old != current:
            self._save()
        return faces


def _normalize_cff(font: TTFont, *, subset_of_identity: bool = False) -> bool:
    if "CFF2" in font or "fvar" in font:
        return False
    if "CFF " not in font:
        return "glyf" in font
    top = font["CFF "].cff.topDictIndex[0]
    ros = getattr(top, "ROS", None)
    if not ros:
        return True
    names = {old: f"cid{index:05}" if index else ".notdef" for index, old in enumerate(top.charset)}
    if all(old == new for old, new in names.items()):
        return True
    if not subset_of_identity and (
        font["name"].getDebugName(6) not in _BUNDLED or ros[:2] != ("Adobe", "Identity")
    ):
        return False
    # TextWriter puts GIDs into the PDF CID stream. The regional Noto CFF maps the
    # same outlines to global CIDs, so keep order and renumber CFF charset entries.
    strings = top.CharStrings
    strings.charStrings = {names[key]: value for key, value in strings.charStrings.items()}
    top.charset = list(names.values())
    return True


def _coverage(font: TTFont) -> frozenset[int]:
    return frozenset(
        code for code, glyph in (font.getBestCmap() or {}).items() if glyph != ".notdef"
    )


def _compact_cff(font: TTFont, points: frozenset[int]) -> bool:
    # Other CID faces are supported only when their original outline order is
    # already safe. The known regional Noto faces can be normalized after the cut.
    top = font["CFF "].cff.topDictIndex[0]
    ros = getattr(top, "ROS", None)
    known_noto = (
        ros and ros[:2] == ("Adobe", "Identity") and font["name"].getDebugName(6) in _BUNDLED
    )
    if not known_noto and not _normalize_cff(font):
        return False
    options = subset.Options()
    options.layout_features = []
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.name_legacy = True
    cutter = subset.Subsetter(options=options)
    cutter.populate(unicodes=points | _EDITOR_LATIN)
    cutter.subset(font)
    return _normalize_cff(font, subset_of_identity=True)


def _prepare(
    data: bytes, index: int, source: str, compact_points: frozenset[int] | None = None
) -> FontFace | None:
    try:
        with TTFont(
            BytesIO(data),
            fontNumber=index,
            recalcBBoxes=False,
            recalcTimestamp=False,
            lazy=True if compact_points is not None else None,
        ) as font:
            info = _info(font)
            if not info.family or not _allowed(info.fs_type):
                return None
            if len(data) < _COMPACT_MIN_BYTES or "CFF " not in font:
                compact_points = None
            if compact_points is not None:
                if not _compact_cff(font, compact_points):
                    return None
            elif not _normalize_cff(font):
                return None
            glyphs = _coverage(font)
            if not glyphs:
                return None
            digest = sha256(data)
            if compact_points is not None:
                digest.update(b"\x00FRPDF-editor-font\x00")
                for point in sorted(glyphs):
                    digest.update(point.to_bytes(4, "big"))
            category = {"serif": "Serif", "sans": "Sans", "mono": "Mono"}[info.category]
            prefix, suffix = f"FRPDF-{category}-", f"-{index:x}"
            # MuPDF caps its reported font name at 31 ASCII bytes. Keep the face
            # index inside that limit, even when a collection has multiple faces.
            family = prefix + digest.hexdigest()[: 31 - len(prefix) - len(suffix)] + suffix
            for record in font["name"].names:
                if record.nameID in (1, 3, 4, 6, 16, 21):
                    record.string = family
            output = BytesIO()
            font.flavor = None
            font.save(output, reorderTables=compact_points is None)
        prepared = output.getvalue()
        if not pymupdf.Font(fontbuffer=prepared).is_writable:
            return None
        return FontFace(
            info.family,
            info.name,
            family,
            source,
            info.fs_type,
            info.weight,
            info.italic,
            sha256(prepared).hexdigest(),
            prepared,
            glyphs,
        )
    except _FONT_ERRORS:
        logger.debug("无法准备 %s 字体字面 %d", source, index, exc_info=True)
        return None


@lru_cache(maxsize=16)
def _file_face(
    path: Path,
    index: int,
    mtime: int,
    size: int,
    source: str,
    compact_points: frozenset[int] | None = None,
) -> FontFace | None:
    try:
        return _prepare(path.read_bytes(), index, source, compact_points)
    except OSError:
        return None


@lru_cache(maxsize=8)
def _embedded_face(data: bytes, compact_points: frozenset[int] | None = None) -> FontFace | None:
    return _prepare(data, 0, "embedded", compact_points)


def _pdf_faces(
    document: PdfDocument,
    page_index: int,
    request: FontRequest,
    compact_points: frozenset[int] | None,
) -> Iterator[FontFace]:
    page_fonts = document._pdf.get_page_fonts(page_index, full=True)
    key = _family_key(request.name)
    seen = set()
    for xref, extension, _, name, *_ in page_fonts:
        if xref in seen or extension not in {"otf", "ttf", "woff", "woff2"}:
            continue
        if request.font_xref:
            if request.font_xref != xref:
                continue
        elif not key or _family_key(name) != key:
            continue
        seen.add(xref)
        try:
            data = document._pdf.extract_font(xref)[3]
        except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase):
            continue
        compact = compact_points if extension != "ttf" and len(data) >= _COMPACT_MIN_BYTES else None
        if data and (face := _embedded_face(data, compact)):
            yield face


def _run(text: str, face: FontFace, request: FontRequest) -> FontRun:
    return FontRun(text, face, request.bold and not face.bold, request.italic and not face.italic)


class FontResolver:
    """Resolve real font faces by PDF name, style, coverage and embedding permission."""

    def __init__(
        self,
        *,
        system_fonts: Iterable[Path] | None = None,
        bundled_directory: Path | None = None,
        cache_path: Path | None = None,
        compact_cff: bool = False,
    ) -> None:
        paths = None if system_fonts is None else tuple(dict.fromkeys(system_fonts))
        if cache_path is None and paths is None:
            cache_path = app_data_directory() / "font-index.json"
        self._index = _FontIndex(paths, cache_path)
        self._bundled_directory = bundled_directory
        self._compact_cff = compact_cff

    def _bundled(self, filename: str, compact_points: frozenset[int] | None) -> FontFace | None:
        filename += ".otf"
        path = (
            self._bundled_directory / filename
            if self._bundled_directory is not None
            else resource_file(f"fonts/{filename}")
        )
        if path is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        compact = compact_points if stat.st_size >= _COMPACT_MIN_BYTES else None
        return _file_face(path, 0, stat.st_mtime_ns, stat.st_size, "bundled", compact)

    def _candidates(
        self,
        request: FontRequest,
        document: PdfDocument | None,
        page_index: int | None,
        points: set[int],
    ) -> Iterator[FontFace]:
        compact_points = frozenset(points - _EDITOR_LATIN) if self._compact_cff else None
        key = _family_key(request.name)
        category = _category(request.name)
        preferred_family = "Serif" if category == "serif" else "Sans"
        preferred_weight = "Bold" if request.bold else "Regular"
        cjk = any(0x2E80 <= point <= 0x9FFF or 0x20000 <= point <= 0x3FFFF for point in points)
        preferred = {
            "serif": ("simsun", "nsimsun") if cjk else ("timesnewroman", "cambria"),
            "sans": ("microsoftyahei", "simhei") if cjk else ("arial", "calibri", "segoeui"),
            "mono": ("couriernew", "consolas"),
        }[category]

        def rank(candidate: tuple[Path, int, int, int, _FaceInfo]) -> tuple[int, bool, int]:
            info = candidate[-1]
            matches = (i for i, name in enumerate(preferred) if name in info.keys)
            weight_difference = abs(info.weight - (700 if request.bold else 400))
            return next(matches, len(preferred)), info.italic != request.italic, weight_difference

        system = self._index.candidates()
        exact = [item for item in system if key and key in item[-1].keys]
        exact.sort(key=lambda item: rank(item)[1:])
        for path, index, mtime, size, _ in exact:
            compact = (
                compact_points
                if path.suffix.casefold() != ".ttf" and size >= _COMPACT_MIN_BYTES
                else None
            )
            if face := _file_face(path, index, mtime, size, "system", compact):
                yield face
        if document is not None and page_index is not None:
            yield from _pdf_faces(document, page_index, request, compact_points)
        similar = [item for item in system if item[-1].category == category and item not in exact]
        similar.sort(key=rank)
        for path, index, mtime, size, _ in similar:
            compact = (
                compact_points
                if path.suffix.casefold() != ".ttf" and size >= _COMPACT_MIN_BYTES
                else None
            )
            if face := _file_face(path, index, mtime, size, "system", compact):
                yield face
        default = f"Noto{preferred_family}SC-{preferred_weight}"
        bundled = sorted(_BUNDLED, key=lambda name: (name != default, preferred_weight not in name))
        for name in bundled:
            if face := self._bundled(name, compact_points):
                yield face

    def resolve(
        self,
        text: str,
        request: FontRequest = FontRequest(),
        *,
        document: PdfDocument | None = None,
        page_index: int | None = None,
    ) -> tuple[FontRun, ...]:
        """Pick a full-coverage face or assign explicit, embeddable fallback runs."""
        if not text:
            return ()
        if (document is None) != (page_index is None):
            raise ValueError("查找 PDF 内嵌字体需要文档和页码")
        points = {ord(char) for char in text if char not in "\r\n"} or {ord(" ")}
        available: dict[int, FontFace] = {}
        for face in self._candidates(request, document, page_index, points):
            wanted = points & face._coverage
            if not wanted:
                continue
            font = face.mupdf_font()
            covered = {point for point in wanted if font.has_glyph(point)}
            if covered == points:
                return (_run(text, face, request),)
            for point in covered:
                available.setdefault(point, face)
        missing = points.difference(available)
        if missing:
            sample = "、".join(f"U+{point:04X}" for point in sorted(missing)[:8])
            raise FontResolutionError(f"找不到可嵌入字形（{sample}）")
        default = next(iter(available.values()))
        return tuple(
            _run("".join(chars), face, request)
            for face, chars in groupby(text, key=lambda char: available.get(ord(char), default))
        )


def has_protected_embedded_font(pdf: pymupdf.Document) -> bool:
    """Identify page fonts that PyMuPDF must not subset during a full save."""
    seen = set()
    for page_index in range(pdf.page_count):
        for xref, extension, _, name, *_ in pdf.get_page_fonts(page_index, full=True):
            if xref in seen or extension not in {"otf", "ttf", "woff", "woff2"}:
                continue
            if len(name) > 6 and name[6] == "+":  # Already skipped by the subsetter.
                continue
            seen.add(xref)
            try:
                data = pdf.extract_font(xref)[3]
                if data:
                    with TTFont(BytesIO(data), lazy=True) as font:
                        if "OS/2" not in font or not _allowed(int(font["OS/2"].fsType)):
                            return True
            except _FONT_ERRORS:
                return True  # Keep bytes when permission cannot be established.
    return False
