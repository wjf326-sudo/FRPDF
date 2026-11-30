from pathlib import Path

import pymupdf
import pytest
from spikes.trial_fonts import _installed_faces, resolve_char

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "assets/fonts"


def test_embedded_face_and_missing_glyph_fallback() -> None:
    with pymupdf.open(ROOT / "tests/corpus/synthetic/subset_font.pdf") as doc:
        page = doc[0]
        kept = resolve_char(page, "NotoSansSC-Regular", "集", FONTS)
        added = resolve_char(page, "NotoSansSC-Regular", "龘", FONTS)
        assert kept.source.startswith("内嵌")
        assert added.font.has_glyph(ord("龘"))
        assert added.source.startswith("内置文件")
        with pytest.raises(ValueError, match="缺少"):
            resolve_char(page, "NotoSansSC-Regular", chr(0x10FFFF), FONTS)


def test_original_cjk_resource_for_builtin_song() -> None:
    with pymupdf.open(ROOT / "tests/corpus/synthetic/table.pdf") as doc:
        assert resolve_char(doc[0], "Song", "量", FONTS).resource == "china-ss"


def test_installed_regular_and_bold_can_be_found_by_internal_names(tmp_path: Path) -> None:
    for weight in ("Regular", "Bold"):
        (tmp_path / f"unrelated-{weight}.otf").write_bytes(
            (FONTS / f"NotoSansSC-{weight}.otf").read_bytes()
        )
    index = _installed_faces((tmp_path,))
    assert index["notosanssc"][0].name == "unrelated-Regular.otf"
    assert index["notosansscbold"][0].name == "unrelated-Bold.otf"
