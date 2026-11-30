"""阶段 0.4 的裁剪作用域和删除范围回归。"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from spikes.image_content import StreamRefusal, plan_edit
from spikes.image_trial import MOVE, TrialSpec, _commit, run_case
from spikes.trial_geometry import Matrix6, scale_about, translation
from spikes.trial_stream import new_stream

CORPUS = Path(__file__).resolve().parent / "corpus" / "synthetic"


def _render(page: pymupdf.Page) -> Image.Image:
    return page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False).pil_image()


def _source_image() -> pymupdf.Pixmap:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), 0)
    pixmap.set_rect(pixmap.irect, (200, 40, 40))
    return pixmap


@pytest.mark.visual
@pytest.mark.parametrize(
    ("operation", "transform", "visible"),
    [
        ("move", MOVE, (200, 180, 320, 300)),
        ("scale", scale_about(0.5, 0.5, 200, 200), (170, 170, 230, 230)),
    ],
)
def test_dedicated_clip_moves_with_image_across_nested_q(
    operation: str, transform: Matrix6, visible: tuple[int, int, int, int], tmp_path: Path
) -> None:
    with pymupdf.open(stream=(CORPUS / "clipped_image.pdf").read_bytes()) as fixture:
        initial = _render(fixture[0])
        source = fixture[0].read_contents()
        drawing = b"240 0 0 240 80 472 cm\n/fzImg0 Do\n"
        assert source.count(drawing) == 1
        nested = source.replace(drawing, b"q\n" + drawing + b"Q\n", 1)
        fixture[0].set_contents(new_stream(fixture, nested))
        assert initial.tobytes() == _render(fixture[0]).tobytes()
        data = fixture.tobytes()
    with pymupdf.open(stream=data) as document:
        document.journal_enable()
        _commit(document, 0, plan_edit(document[0], 0, operation, transform), operation)

        expected = initial.copy()
        expected.paste((255, 255, 255), (280, 280, 520, 520))
        expected.paste(initial.getpixel((400, 400)), tuple(2 * value for value in visible))
        assert _render(document[0]).tobytes() == expected.tobytes()

        document.journal_undo()
        assert _render(document[0]).tobytes() == initial.tobytes()
        document.journal_redo()
        assert _render(document[0]).tobytes() == expected.tobytes()

    spec = TrialSpec("nested-clip.pdf", 0, 0, operation, "regression")
    result = run_case(data, spec, save_dir=tmp_path)
    assert result["status"] == "pass", result["reason"]
    assert result["clip_leak_pixels"] == 0
    assert result["save_reopen"].startswith(("fonttools", "native"))


@pytest.mark.visual
def test_nested_image_keeps_rectangular_clip_shared_with_vector() -> None:
    data = (CORPUS / "clipped_image.pdf").read_bytes()
    with pymupdf.open(stream=data) as document, pymupdf.open(stream=data) as reference:
        source = document[0].read_contents()
        drawing = b"240 0 0 240 80 472 cm\n/fzImg0 Do\n"
        assert source.count(drawing) == 1
        sibling = b"Q\n0 1 0 rg 140 540 20 20 re f\n"
        original_content = source.replace(drawing, b"q\n" + drawing + sibling, 1)
        document[0].set_contents(new_stream(document, original_content))
        expected_content = original_content.replace(b"80 472 cm", b"180 387 cm", 1)
        reference[0].set_contents(new_stream(reference, expected_content))
        assert _render(document[0]).tobytes() != _render(reference[0]).tobytes()
        document.journal_enable()

        change = translation(100, 85)
        _commit(document, 0, plan_edit(document[0], 0, "move", change), "move")
        assert _render(document[0]).tobytes() == _render(reference[0]).tobytes()


def _text_clip_fixture(
    mode: int = 7,
    reset_mode: bool = False,
    sibling: bool = False,
    text_show: bytes = b"(H) Tj",
) -> bytes:
    with pymupdf.open() as fixture:
        page = fixture.new_page(width=520, height=320)
        xref = page.insert_image((20, 80, 210, 195), pixmap=_source_image())
        page.insert_font(fontname="helv")
        content = page.read_contents().strip()
        assert content.startswith(b"q\n") and content.endswith(b"\nQ")
        mode_reset = b" 0 Tr" if reset_mode else b""
        clip = b"q BT /helv 180 Tf %d Tr 20 100 Td %b%b ET " % (mode, text_show, mode_reset)
        page.set_contents(new_stream(fixture, clip + content[2:-2] + b" Q"))
        if sibling:
            page.insert_image((280, 80, 390, 195), xref=xref)
        return fixture.tobytes()


@pytest.mark.parametrize(
    ("mode", "reset_mode"), [(4, False), (5, False), (6, False), (7, False), (7, True)]
)
def test_text_clipping_is_refused_before_editing(
    mode: int, reset_mode: bool, tmp_path: Path
) -> None:
    data = _text_clip_fixture(mode, reset_mode)
    with pymupdf.open(stream=data) as document:
        document.journal_enable()
        page = document[0]
        stream = page.read_contents()
        resources = document.xref_get_key(page.xref, "Resources")
        before = _render(page).tobytes()
        with pytest.raises(StreamRefusal, match="裁剪"):
            plan_edit(page, 0, "move", MOVE)
        assert page.read_contents() == stream
        assert document.xref_get_key(page.xref, "Resources") == resources
        assert _render(page).tobytes() == before
        assert not document.journal_can_do()["undo"]

    spec = TrialSpec("text-clip.pdf", 0, 0, "move", "regression")
    result = run_case(data, spec, save_dir=tmp_path)
    assert result["status"] == "refused", result["reason"]
    assert result["save_reopen"] == "未保存"


def test_text_clipping_does_not_refuse_image_after_graphics_state_is_restored() -> None:
    with pymupdf.open(stream=_text_clip_fixture(sibling=True)) as document:
        assert len(document[0].get_image_info()) == 2
        plan_edit(document[0], 1, "move", MOVE)


@pytest.mark.parametrize("text_show", [b"() Tj", b"[() -2 ()] TJ"])
def test_empty_text_show_does_not_clip_image(text_show: bytes) -> None:
    with pymupdf.open(stream=_text_clip_fixture(text_show=text_show)) as document:
        assert _render(document[0]).getpixel((120, 240)) == (200, 40, 40)
        plan_edit(document[0], 0, "move", MOVE)


def _crossing_path_fixture(with_clip: bool = False) -> tuple[bytes, bytes]:
    with pymupdf.open() as fixture:
        page = fixture.new_page(width=320, height=200)
        image_xref = page.insert_image((32, 40, 96, 104), pixmap=_source_image())
        name = page.get_images()[0][7].encode("ascii")
        draw = b"/" + name + b" Do"
        clip = b"44 110 36 28 re W n " if with_clip else b""
        draw_target = b"q " + clip + b"64 0 0 64 32 96 cm " + draw
        rest = (
            b" 0.015625 0 0 0.015625 -0.5 -1.5 cm 35 25 80 35 re Q 1 0 0 rg f\n"
            b"q 64 0 0 64 150 96 cm " + draw + b" Q"
        )
        page.set_contents(new_stream(fixture, draw_target + rest))
        fixture.new_page(width=320, height=200).insert_image((32, 40, 96, 104), xref=image_xref)
        return fixture.tobytes(), draw_target.removesuffix(draw) + rest


def test_move_rejects_clip_with_path_crossing_its_graphics_scope() -> None:
    data, _ = _crossing_path_fixture(with_clip=True)
    with pymupdf.open(stream=data) as document:
        document.journal_enable()
        page = document[0]
        source = page.get_contents()
        before = _render(page).tobytes()
        with pytest.raises(StreamRefusal, match="裁剪"):
            plan_edit(page, 0, "move", MOVE)
        assert page.get_contents() == source
        assert _render(page).tobytes() == before
        assert not document.journal_can_do()["undo"]


@pytest.mark.visual
def test_delete_occurrence_keeps_path_painted_after_q_and_shared_image(tmp_path: Path) -> None:
    data, expected_content = _crossing_path_fixture()
    with (
        pymupdf.open(stream=data) as document,
        pymupdf.open(stream=data) as reference,
    ):
        assert len(document[0].get_image_info()) == 2
        assert len(document[0].get_drawings()) == 1
        reference[0].set_contents(new_stream(reference, expected_content))
        document.journal_enable()
        _commit(document, 0, plan_edit(document[0], 0, "delete", None), "delete")
        assert len(document[0].get_image_info()) == 1
        assert len(document[0].get_drawings()) == 1
        assert _render(document[0]).tobytes() == _render(reference[0]).tobytes()
        assert _render(document[1]).tobytes() == _render(reference[1]).tobytes()

    spec = TrialSpec("shared-current-path.pdf", 0, 0, "delete", "regression")
    result = run_case(data, spec, save_dir=tmp_path)
    assert result["status"] == "pass", result["reason"]
    assert result["other_pages_identical"]
    assert result["save_reopen"].startswith(("fonttools", "native"))
