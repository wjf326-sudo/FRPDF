"""Resolve release metadata and legal documents without network access."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path
from urllib.parse import urlsplit

from frpdf.resources import resource_file

_CHECKOUT = Path(__file__).resolve().parents[2]
_SOURCE_LABELS = {"source", "source code"}


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """Version and available locations for the corresponding project source."""

    version: str
    source_url: str | None = None
    source_directory: Path | None = None


def https_url(value: str) -> str | None:
    """Accept a browser link with an HTTPS host and no embedded credentials."""
    if "\\" in value or any(character.isspace() or ord(character) < 32 for character in value):
        return None
    try:
        target = urlsplit(value)
        if target.scheme == "https" and target.hostname and target.username is None:
            return value
    except ValueError:
        return None
    return None


def _checkout() -> Path | None:
    if not hasattr(sys, "_MEIPASS") and (_CHECKOUT / "src/frpdf/__init__.py").is_file():
        return _CHECKOUT
    return None


def _project_info(path: Path, checkout: Path | None) -> ReleaseInfo | None:
    try:
        with path.open("rb") as file:
            project = tomllib.load(file).get("project", {})
    except (OSError, ValueError):
        return None
    version = project.get("version")
    if project.get("name") != "frpdf" or not isinstance(version, str) or not version:
        return None
    urls = project.get("urls", {})
    source = next(
        (
            link
            for label, value in urls.items()
            if label.casefold() in _SOURCE_LABELS
            and isinstance(value, str)
            and (link := https_url(value))
        ),
        None,
    )
    return ReleaseInfo(version, source, checkout)


def release_info() -> ReleaseInfo:
    """Read version and source metadata for the checkout, frozen build or wheel."""
    checkout = _checkout()
    project = checkout / "pyproject.toml" if checkout else resource_file("release/pyproject.toml")
    if project is not None and (info := _project_info(project, checkout)) is not None:
        source_link = resource_file("release/source-url.txt") if checkout is None else None
        if source_link is not None:
            try:
                source = https_url(source_link.read_text(encoding="utf-8").strip())
            except (OSError, UnicodeError):
                source = None
            if source is not None:
                return ReleaseInfo(info.version, source)
        return info
    try:
        package = metadata("frpdf")
    except PackageNotFoundError:
        return ReleaseInfo("0+unknown", source_directory=checkout)
    source = None
    for entry in package.get_all("Project-URL", []):
        label, _, value = entry.partition(",")
        if label.strip().casefold() in _SOURCE_LABELS and (source := https_url(value.strip())):
            break
    return ReleaseInfo(package["Version"], source, checkout)


def read_license_text(filename: str) -> str | None:
    """Read a shipped project license or notice as UTF-8 text."""
    bundle = getattr(sys, "_MEIPASS", None)
    checkout = _checkout()
    if bundle is not None:
        path = Path(bundle) / "licenses" / filename
    elif checkout is not None:
        path = checkout / filename
    else:
        path = resource_file(f"licenses/{filename}")
    if path is not None:
        try:
            return path.read_text(encoding="utf-8-sig") or None
        except (OSError, UnicodeError):
            pass
    return None
