# -*- mode: python -*-
"""Build the FRPDF application and its Windows onedir runtime."""

import os
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from shutil import copyfile

from PyInstaller.config import CONF
from PyInstaller.utils.hooks import collect_dynamic_libs, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
ICON_DIR = ROOT / "assets" / "icons"
FONT_DIR = ROOT / "assets" / "fonts"
LICENSE_DIR = ROOT / "packaging" / "licenses"
IS_WINDOWS = sys.platform == "win32"

_WINDOWS_QT_PLUGINS = {
    "imageformats/qico.dll",
    "platforms/qoffscreen.dll",
    "platforms/qwindows.dll",
    "styles/qmodernwindowsstyle.dll",
}
_UNUSED_QT_BINARIES = {"opengl32sw.dll", "qt6network.dll", "qt6svg.dll"}


def _keep_windows_binary(entry: tuple[str, str, str]) -> bool:
    destination = Path(entry[0])
    plugin_directory = Path("PySide6/plugins")
    if destination.is_relative_to(plugin_directory):
        return destination.relative_to(plugin_directory).as_posix() in _WINDOWS_QT_PLUGINS
    return destination.name.casefold() not in _UNUSED_QT_BINARIES

data = [
    (str(ICON_DIR / "frpdf.png"), "assets/icons"),
    (str(ICON_DIR / "frpdf.ico"), "assets/icons"),
    (str(FONT_DIR / "NotoSansSC-Regular.otf"), "assets/fonts"),
    (str(FONT_DIR / "NotoSansSC-Bold.otf"), "assets/fonts"),
    (str(FONT_DIR / "NotoSerifSC-Regular.otf"), "assets/fonts"),
    (str(FONT_DIR / "NotoSerifSC-Bold.otf"), "assets/fonts"),
    (str(FONT_DIR / "OFL.txt"), "assets/fonts"),
    (str(ROOT / "docs/user-guide.md"), "assets/docs"),
    (str(ROOT / "pyproject.toml"), "assets/release"),
    (str(ROOT / "LICENSE"), "licenses"),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "licenses"),
    (str(ROOT / "src/frpdf/vendor/pdf2docx/LICENSE"), "licenses/pdf2docx"),
    (str(LICENSE_DIR / "LGPL-3.0.txt"), "licenses/qt"),
    (str(LICENSE_DIR / "GPL-3.0.txt"), "licenses/qt"),
    (str(ROOT / "packaging" / "ChineseSimplified.LICENSE.txt"), "licenses/inno-setup"),
    (str(LICENSE_DIR / "Inno-Setup.txt"), "licenses/inno-setup"),
]
if source_url := os.environ.get("FRPDF_BUILD_SOURCE_URL"):
    source_link = Path(CONF["workpath"]) / "source-url.txt"
    source_link.parent.mkdir(parents=True, exist_ok=True)
    source_link.write_text(source_url, encoding="utf-8")
    data.append((str(source_link), "assets/release"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    data.append((str(python_license), "licenses/python"))

for distribution in (
    "et-xmlfile",
    "fonttools",
    "lxml",
    "numpy",
    "openpyxl",
    "Pillow",
    "pikepdf",
    "pymupdf-lite",
    "PyInstaller",
    "PySide6-Essentials",
    "python-docx",
    "shiboken6",
    "typing-extensions",
):
    data.extend(copy_metadata(distribution))
try:
    data.extend(copy_metadata("frpdf"))
except PackageNotFoundError:
    pass

excludes = ["cv2", "pandas"]
if IS_WINDOWS:
    excludes.extend(["PySide6.QtNetwork", "PySide6.QtSvg"])
analysis = Analysis(
    [str(ROOT / "src/frpdf/__main__.py")],
    pathex=[str(ROOT / "src")],
    binaries=collect_dynamic_libs("pymupdf"),
    datas=data,
    excludes=excludes,
)
if IS_WINDOWS:
    # The GUI uses QWidget raster painting, PNG/ICO assets and the Windows style.
    # Keep the native platform and the same offscreen backend used by CI smoke tests.
    analysis.binaries = [entry for entry in analysis.binaries if _keep_windows_binary(entry)]
    analysis.datas = [
        entry for entry in analysis.datas
        if not Path(entry[0]).match("PySide6/translations/qt_help_*.qm")
    ]
archive = PYZ(analysis.pure)
exe = EXE(
    archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="FRPDF",
    icon=str(ICON_DIR / "frpdf.ico"),
    console=False,
    upx=False,
)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="FRPDF", upx=False)
for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
    copyfile(ROOT / name, Path(bundle.name) / name)
