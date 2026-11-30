# -*- mode: python -*-
"""Windows onedir build for the stage 0.7 smoke test."""

from importlib.metadata import PackageNotFoundError
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
NAME = "FRPDF-Phase07-Smoke"

datas = [
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "licenses"),
    (str(ROOT / "src/frpdf/vendor/pdf2docx/LICENSE"), "licenses/pdf2docx"),
]
for distribution in (
    "fonttools",
    "lxml",
    "numpy",
    "opencv-python-headless",
    "opencv-python",
    "Pillow",
    "pymupdf-lite",
    "PyInstaller",
    "PySide6-Essentials",
    "python-docx",
    "shiboken6",
    "typing-extensions",
):
    try:
        datas.extend(copy_metadata(distribution))
    except PackageNotFoundError:
        continue

# PyMuPDF loads its native DLL beside the package. Qt, NumPy, cv2 and docx use
# PyInstaller's standard hooks.
binaries = collect_dynamic_libs("pymupdf")

analysis = Analysis(
    [str(ROOT / "spikes/run_package_smoke.py")],
    pathex=[str(ROOT), str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    # The smoke uses Table.extract() and openpyxl, not Table.to_pandas().
    excludes=["pandas"],
)
archive = PYZ(analysis.pure)
exe = EXE(archive, analysis.scripts, [], exclude_binaries=True, name=NAME, console=True, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name=NAME, upx=False)
