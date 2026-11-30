"""Font selection uses verified faces, including collections and explicit fallback runs."""

import json
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from fontTools import subset
from fontTools.ttLib import TTCollection, TTFont

from frpdf.core.document import PdfDocument
from frpdf.core.fonts import FontRequest, FontResolutionError, FontResolver
from frpdf.resources import resource_file


def _small_font(text: str, fs_type: int = 8) -> bytes:
    data = BytesIO(pymupdf.Font("china-ss").buffer)
    with TTFont(data, recalcTimestamp=False) as font:
        font["OS/2"].fsType = fs_type
        subsetter = subset.Subsetter()
        subsetter.populate(text=text)
        subsetter.subset(font)
        output = BytesIO()
        font.save(output)
        return output.getvalue()


@pytest.mark.parametrize(
    ("name", "family", "bold"), [("宋体", "Serif", False), ("黑体", "Sans", True)]
)
def test_bundled_fonts_resolve_alias_and_preserve_same_bytes(
    name: str, family: str, bold: bool
) -> None:
    original = "中英混排 Mixed 2026"
    resolver = FontResolver(system_fonts=())
    (run,) = resolver.resolve(original, FontRequest("ABCDEF+" + name, bold, italic=True))
    assert run.text == original and run.face.family == f"Noto {family} SC"
    assert run.face.bold == bold and run.synthetic_italic and not run.synthetic_bold
    with TTFont(BytesIO(run.face.data), lazy=True) as font:
        assert font["name"].getDebugName(1) == run.face.qt_family
        assert font["OS/2"].fsType == 0
    native = run.face.mupdf_font()
    assert native.buffer == run.face.data
    assert all(native.has_glyph(ord(char), fallback=0) for char in original)
    with pytest.raises(FontResolutionError, match="U\\+10FFFE"):
        resolver.resolve(original + "\U0010fffe", FontRequest(name))


def test_per_character_fallback_joins_neighbouring_glyphs(tmp_path: Path) -> None:
    first, second = tmp_path / "first.ttf", tmp_path / "second.ttf"
    first.write_bytes(_small_font("A中"))
    second.write_bytes(_small_font("B字"))
    resolver = FontResolver(system_fonts=(first, second), bundled_directory=tmp_path)
    runs = resolver.resolve("A中字B中", FontRequest("Droid Sans Fallback"))
    assert tuple(run.text for run in runs) == ("A中", "字B", "中")
    assert runs[0].face is runs[2].face and runs[0].face != runs[1].face
    assert all(run.face.mupdf_font().has_glyph(ord(char)) for run in runs for char in run.text)


def test_ttc_index_recovers_malformed_cache_and_reloads_replaced_font(tmp_path: Path) -> None:
    collection_file = tmp_path / "serif.ttc"
    cache_file = tmp_path / "font-index.json"
    cache_file.write_text("{malformed", encoding="utf-8")
    regular = resource_file("fonts/NotoSerifSC-Regular.otf")
    bold = resource_file("fonts/NotoSerifSC-Bold.otf")
    assert regular is not None and bold is not None
    with TTFont(regular) as first, TTFont(bold) as second:
        collection = TTCollection()
        collection.fonts = [first, second]
        collection.save(collection_file)

    request = FontRequest("Noto Serif SC", bold=True)
    options = dict(system_fonts=(collection_file,), cache_path=cache_file)
    resolver = FontResolver(**options)
    (run,) = resolver.resolve("宋体 TTC", request)
    (unbolded,) = resolver.resolve("宋体 TTC", FontRequest("Noto Serif SC"))
    assert run.face.source == "system" and run.face.bold
    assert run.face.qt_family.endswith("-1")
    assert run.face.mupdf_font().name == run.face.qt_family
    assert unbolded.face.mupdf_font().name == unbolded.face.qt_family
    assert unbolded.face.qt_family != run.face.qt_family
    assert "Noto Serif SC Bold" in cache_file.read_text(encoding="utf-8")
    assert FontResolver(**options).resolve("宋体 TTC", request) == (run,)

    saved_index = json.loads(cache_file.read_text(encoding="utf-8"))
    next(iter(saved_index["files"].values()))[2][1]["weight"] = "invalid weight"
    cache_file.write_text(json.dumps(saved_index), encoding="utf-8")
    assert FontResolver(**options).resolve("宋体 TTC", request) == (run,)

    with TTFont(regular) as first:
        collection.fonts = [first]
        collection.save(collection_file)
    (run,) = resolver.resolve("宋体 TTC", request)
    assert run.face.source == "system" and not run.face.bold and run.synthetic_bold
    assert "Noto Serif SC Bold" not in cache_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("fs_type", [0x0002, 0x0004, 0x0100, 0x0200])
def test_font_with_embedding_or_subsetting_restrictions_does_not_win(
    fs_type: int, tmp_path: Path
) -> None:
    path = tmp_path / "protected.ttf"
    path.write_bytes(_small_font("受限A", fs_type))
    request = FontRequest("Droid Sans Fallback")
    (run,) = FontResolver(system_fonts=(path,)).resolve("受限A", request)
    assert run.face.source == "bundled" and run.face.fs_type == 0


def test_pdf_embedded_face_precedes_similar_fonts_when_it_has_all_glyphs() -> None:
    text = "原字体A"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        writer = pymupdf.TextWriter(page.rect)
        writer.append((40, 60), text, font=pymupdf.Font(fontbuffer=_small_font(text)))
        writer.write_text(page)
        xref, _, _, name, *_ = page.get_fonts()[0]
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as pdf:
        resolver = FontResolver(system_fonts=())
        request = FontRequest(name, font_xref=xref)
        (same,) = resolver.resolve(text, request, document=pdf, page_index=0)
        (changed,) = resolver.resolve(text + "新", request, document=pdf, page_index=0)
    assert same.face.source == "embedded" and changed.face.source == "bundled"


def test_compact_editor_cff_keeps_outlines_metrics_and_latin_cache() -> None:
    text = "中文段落 Start 2026"
    request = FontRequest("黑体")
    full = FontResolver(system_fonts=()).resolve(text, request)[0].face
    resolver = FontResolver(system_fonts=(), compact_cff=True)
    compact = resolver.resolve(text, request)[0].face
    assert len(compact.data) < len(full.data) // 20
    assert compact.family == full.family and compact.fs_type == full.fs_type
    assert compact.mupdf_font().name == compact.qt_family != full.qt_family

    masks = []
    for face in (full, compact):
        native = face.mupdf_font()
        assert native.text_length(text, fontsize=16.5) == pytest.approx(
            full.mupdf_font().text_length(text, fontsize=16.5), abs=0.001
        )
        with pymupdf.open() as document:
            page = document.new_page(width=500, height=120)
            writer = pymupdf.TextWriter(page.rect)
            writer.append((42, 65), text, font=native, fontsize=16.5)
            writer.write_text(page)
            masks.append(page.get_pixmap(dpi=144).samples)
        with TTFont(BytesIO(face.data), lazy=True) as parsed:
            assert parsed["name"].getDebugName(13)
    assert masks[0] == masks[1]
    assert resolver.resolve(text + " Extra +9\u00a0", request)[0].face is compact

    extra = "龘"
    assert not compact.mupdf_font().has_glyph(ord(extra))
    expanded = resolver.resolve(text + extra, request)[0].face
    assert expanded.qt_family != compact.qt_family
    assert all(expanded.mupdf_font().has_glyph(ord(char)) for char in text + extra)


def test_compact_editor_mode_leaves_true_type_face_unchanged(tmp_path: Path) -> None:
    font = tmp_path / "fallback.ttf"
    font.write_bytes(pymupdf.Font("china-ss").buffer)
    request = FontRequest("Droid Sans Fallback")
    ordinary = FontResolver(system_fonts=(font,)).resolve("中英 ABC", request)[0].face
    editor = (
        FontResolver(system_fonts=(font,), compact_cff=True).resolve("中英 ABC", request)[0].face
    )
    assert ordinary.qt_family == editor.qt_family and ordinary.data == editor.data
