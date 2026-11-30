"""合成语料的预期特征。重点核对内联图、共享对象、裁剪和 CropBox。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

from corpus_verify import sample_for, verify_corpus, verify_sample
from make_corpus import SAMPLES, build_corpus, build_sample, load_font_files
from noto_cff import normalize_noto


def _font_dir() -> Path:
    return load_font_files().sans_regular.parent


@pytest.fixture(scope="module")
def corpus_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dest = tmp_path_factory.mktemp("synthetic")
    build_corpus(dest)
    return dest


@pytest.mark.parametrize("sample_id", [spec.sample_id for spec in SAMPLES])
def test_sample_has_its_expected_features(corpus_dir: Path, sample_id: str) -> None:
    spec = sample_for(sample_id)
    problems = verify_sample(corpus_dir / spec.filename, spec, _font_dir())
    assert problems == []


def test_manifest_and_all_samples(corpus_dir: Path) -> None:
    assert verify_corpus(corpus_dir) == []


@pytest.mark.visual
@pytest.mark.parametrize("name", ["zh_sans", "zh_serif", "subset_font"])
def test_chinese_paragraphs_have_visible_ink(corpus_dir: Path, name: str) -> None:
    with pymupdf.open(corpus_dir / f"{name}.pdf") as doc:
        page = doc[0]
        for block in page.get_text("blocks"):
            clip = pymupdf.Rect(block[:4])
            pixels = page.get_pixmap(clip=clip, dpi=144, colorspace=pymupdf.csGRAY)
            assert sum(level < 200 for level in pixels.samples) > pixels.width * pixels.height / 100


@pytest.mark.parametrize("family", ["Sans", "Serif"])
@pytest.mark.parametrize("weight", ["Regular", "Bold"])
def test_noto_embeds_the_source_outline_at_the_textwriter_cid(family: str, weight: str) -> None:
    path = _font_dir() / f"Noto{family}SC-{weight}.otf"
    with TTFont(path) as original, TTFont(BytesIO(normalize_noto(path.read_bytes()))) as writing:
        for char in "黑体宋集":
            original_name = original.getBestCmap()[ord(char)]
            gid = original.getGlyphID(original_name)
            writing_name = writing.getBestCmap()[ord(char)]
            assert writing_name == f"cid{gid:05}"
            source, embedded = RecordingPen(), RecordingPen()
            original.getGlyphSet()[original_name].draw(source)
            writing.getGlyphSet()[writing_name].draw(embedded)
            assert source.value and source.value == embedded.value


def test_subset_prefix_is_repeatable(tmp_path: Path) -> None:
    fonts = load_font_files()
    left = build_sample("subset_font", tmp_path / "left", fonts)
    right = build_sample("subset_font", tmp_path / "right", fonts)

    def base_name(path: Path) -> str:
        doc = pymupdf.open(path)
        try:
            return str(doc[0].get_fonts(full=True)[0][3])
        finally:
            doc.close()

    assert base_name(left) == base_name(right)
    assert verify_sample(left, sample_for("subset_font"), _font_dir()) == []
