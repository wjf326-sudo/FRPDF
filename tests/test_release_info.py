"""Verify package information without using the working directory or network."""

from __future__ import annotations

import sys
from email.message import Message
from pathlib import Path

import pytest

from frpdf import release_info as release


def _project(path: Path, version: str, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[project]\nname = "frpdf"\nversion = "{version}"\n[project.urls]\nSource = "{source}"\n',
        encoding="utf-8",
    )


def test_checkout_ignores_metadata_and_toml_in_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    marker = checkout / "src/frpdf/__init__.py"
    marker.parent.mkdir(parents=True)
    marker.touch()
    _project(checkout / "pyproject.toml", "1.2.3", "https://example.org/frpdf?tab=src")
    _project(tmp_path / "pyproject.toml", "99.0", "https://example.org/unrelated")
    (checkout / "LICENSE").write_text("条款", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(release, "_CHECKOUT", checkout)
    assert release.release_info() == release.ReleaseInfo(
        "1.2.3", "https://example.org/frpdf?tab=src", checkout
    )
    assert release.read_license_text("LICENSE") == "条款"


def test_frozen_metadata_and_license_belong_to_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "_internal"
    _project(bundle / "assets/release/pyproject.toml", "3.1.4", "https://example.org/frpdf")
    (bundle / "licenses").mkdir()
    (bundle / "licenses/THIRD_PARTY_NOTICES.md").write_text("# 声明", encoding="utf-8")
    (tmp_path / "LICENSE").write_text("unrelated", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert release.release_info() == release.ReleaseInfo("3.1.4", "https://example.org/frpdf")
    assert release.read_license_text("THIRD_PARTY_NOTICES.md") == "# 声明"
    assert release.read_license_text("LICENSE") is None
    source_link = bundle / "assets/release/source-url.txt"
    source_link.write_text("https://example.org/frpdf/tree/0123abcd", encoding="utf-8")
    assert release.release_info() == release.ReleaseInfo(
        "3.1.4", "https://example.org/frpdf/tree/0123abcd"
    )
    source_link.write_text("file:///test/local", encoding="utf-8")
    assert release.release_info() == release.ReleaseInfo("3.1.4", "https://example.org/frpdf")


def test_wheel_metadata_uses_explicit_source_and_matching_license_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = Message()
    package["Version"] = "2.0.0"
    package["Project-URL"] = "Home, https://example.org/other"
    package["Project-URL"] = "Source, file:///C:/Unrelated"
    package["Project-URL"] = "Source Code, https://example.org/source"
    notice = tmp_path / "licenses/THIRD_PARTY_NOTICES.md"
    notice.parent.mkdir()
    notice.write_text("已安装许可", encoding="utf-8")
    monkeypatch.setattr(release, "_CHECKOUT", tmp_path)
    monkeypatch.setattr(release, "metadata", lambda name: package)
    monkeypatch.setattr(release, "resource_file", lambda path: tmp_path / path)
    assert release.release_info() == release.ReleaseInfo("2.0.0", "https://example.org/source")
    assert release.read_license_text("THIRD_PARTY_NOTICES.md") == "已安装许可"


@pytest.mark.parametrize(
    "value",
    ["https://", "http://example.org", "file:///tmp/x", "https://user@example.org", "https://["],
)
def test_source_only_accepts_https_to_a_host_without_credentials(value: str) -> None:
    assert release.https_url(value) is None
