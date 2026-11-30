"""fetch_fonts 的离线行为：已有文件、校验失败、压缩包路径。"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from fetch_fonts import (
    FONTS,
    LICENSE_FILENAME,
    LICENSE_SHA256,
    ArchiveSpec,
    FontChecksumError,
    FontPackageError,
    FontSpec,
    default_font_dir,
    fetch_fonts,
    sha256_bytes,
    sha256_file,
)


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _catalog(
    font_name: str,
    font_bytes: bytes,
    license_bytes: bytes,
    *,
    member_name: str | None = None,
) -> tuple[tuple[FontSpec, ...], dict[str, ArchiveSpec], str, dict[str, bytes]]:
    member = member_name or font_name
    archive = _zip_bytes({member: font_bytes, "LICENSE": license_bytes})
    archives = {
        "demo": ArchiveSpec(
            key="demo",
            url="https://example.test/fonts.zip",
            sha256=hashlib.sha256(archive).hexdigest(),
            version="测试包",
        )
    }
    fonts = (
        FontSpec(
            filename=font_name,
            sha256=hashlib.sha256(font_bytes).hexdigest(),
            family="Demo",
            weight="Regular",
            archive_key="demo",
        ),
    )
    payloads = {archives["demo"].url: archive}
    return fonts, archives, hashlib.sha256(license_bytes).hexdigest(), payloads


def test_pinned_catalog_lists_the_four_static_otfs() -> None:
    names = [font.filename for font in FONTS]
    assert names == [
        "NotoSansSC-Regular.otf",
        "NotoSansSC-Bold.otf",
        "NotoSerifSC-Regular.otf",
        "NotoSerifSC-Bold.otf",
    ]
    assert len({font.sha256 for font in FONTS}) == 4
    assert all(len(font.sha256) == 64 for font in FONTS)
    assert len(LICENSE_SHA256) == 64


def test_installed_fonts_match_pinned_sha256() -> None:
    font_dir = default_font_dir()
    for font in FONTS:
        path = font_dir / font.filename
        assert path.is_file(), path
        assert sha256_file(path) == font.sha256
    license_path = font_dir / LICENSE_FILENAME
    assert sha256_file(license_path) == LICENSE_SHA256


def test_existing_matching_files_are_kept_without_download(tmp_path: Path) -> None:
    fonts, archives, license_sha, payloads = _catalog("Demo-Regular.otf", b"font-bytes", b"license")
    font_path = tmp_path / "Demo-Regular.otf"
    license_path = tmp_path / LICENSE_FILENAME
    font_path.write_bytes(b"font-bytes")
    license_path.write_bytes(b"license")
    calls: list[str] = []

    def downloader(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(payloads[url])

    results = fetch_fonts(
        tmp_path,
        fonts=fonts,
        archives=archives,
        license_sha256=license_sha,
        downloader=downloader,
    )
    assert calls == []
    assert {item.action for item in results} == {"kept"}
    assert font_path.read_bytes() == b"font-bytes"


def test_nested_archive_member_is_written_only_inside_dest(tmp_path: Path) -> None:
    fonts, archives, license_sha, payloads = _catalog(
        "Demo-Regular.otf",
        b"font-bytes",
        b"license",
        member_name="SubsetOTF/SC/Demo-Regular.otf",
    )

    def downloader(url: str, dest: Path) -> None:
        dest.write_bytes(payloads[url])

    fetch_fonts(
        tmp_path,
        fonts=fonts,
        archives=archives,
        license_sha256=license_sha,
        downloader=downloader,
    )
    assert (tmp_path / "Demo-Regular.otf").read_bytes() == b"font-bytes"
    assert (tmp_path / LICENSE_FILENAME).read_bytes() == b"license"
    assert not (tmp_path / "SubsetOTF").exists()


def test_checksum_mismatch_does_not_overwrite(tmp_path: Path) -> None:
    fonts, archives, license_sha, payloads = _catalog("Demo-Regular.otf", b"font-bytes", b"license")
    font_path = tmp_path / "Demo-Regular.otf"
    font_path.write_bytes(b"tampered")

    def downloader(url: str, dest: Path) -> None:
        dest.write_bytes(payloads[url])

    with pytest.raises(FontChecksumError):
        fetch_fonts(
            tmp_path,
            fonts=fonts,
            archives=archives,
            license_sha256=license_sha,
            downloader=downloader,
        )
    assert font_path.read_bytes() == b"tampered"


def test_force_replaces_mismatched_file(tmp_path: Path) -> None:
    fonts, archives, license_sha, payloads = _catalog("Demo-Regular.otf", b"font-bytes", b"license")
    font_path = tmp_path / "Demo-Regular.otf"
    font_path.write_bytes(b"tampered")

    def downloader(url: str, dest: Path) -> None:
        dest.write_bytes(payloads[url])

    results = fetch_fonts(
        tmp_path,
        force=True,
        fonts=fonts,
        archives=archives,
        license_sha256=license_sha,
        downloader=downloader,
    )
    assert font_path.read_bytes() == b"font-bytes"
    assert sha256_bytes(font_path.read_bytes()) == fonts[0].sha256
    assert any(item.filename == "Demo-Regular.otf" and item.action == "written" for item in results)


def test_bad_archive_hash_is_rejected(tmp_path: Path) -> None:
    _fonts, archives, license_sha, _payloads = _catalog(
        "Demo-Regular.otf", b"font-bytes", b"license"
    )

    def downloader(_url: str, dest: Path) -> None:
        dest.write_bytes(b"this is not the pinned archive")

    with pytest.raises(FontChecksumError):
        fetch_fonts(
            tmp_path,
            fonts=_fonts,
            archives=archives,
            license_sha256=license_sha,
            downloader=downloader,
        )
    assert not (tmp_path / "Demo-Regular.otf").exists()


def test_missing_archive_member_raises(tmp_path: Path) -> None:
    archive = _zip_bytes({"LICENSE": b"license"})
    archives = {
        "demo": ArchiveSpec(
            key="demo",
            url="https://example.test/fonts.zip",
            sha256=hashlib.sha256(archive).hexdigest(),
            version="测试包",
        )
    }
    fonts = (
        FontSpec(
            filename="Demo-Regular.otf",
            sha256=hashlib.sha256(b"missing").hexdigest(),
            family="Demo",
            weight="Regular",
            archive_key="demo",
        ),
    )

    def downloader(_url: str, dest: Path) -> None:
        dest.write_bytes(archive)

    with pytest.raises(FontPackageError):
        fetch_fonts(
            tmp_path,
            fonts=fonts,
            archives=archives,
            license_sha256=hashlib.sha256(b"license").hexdigest(),
            downloader=downloader,
        )
