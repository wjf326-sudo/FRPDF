"""下载 Noto Sans SC / Noto Serif SC 静态 OTF，并校验固定的 SHA256。

已经放在目标目录、且校验和一致的文件会原样保留，不会重新下载。
校验和不符时拒绝覆盖，除非传入 ``force=True``。
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("frpdf.fetch_fonts")

USER_AGENT = "FRPDF-fetch-fonts/0.1"
DOWNLOAD_TIMEOUT_SECONDS = 180

LICENSE_FILENAME = "OFL.txt"
LICENSE_SHA256 = "6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2"
LICENSE_MEMBER_NAME = "LICENSE"

SANS_ARCHIVE_URL = (
    "https://github.com/notofonts/noto-cjk/releases/download/Sans2.004/18_NotoSansSC.zip"
)
SANS_ARCHIVE_SHA256 = "4d107c09ada479d3e48b6e78c83835773cbd9214bf6e12cdb7b60f8e068292ec"
SERIF_ARCHIVE_URL = (
    "https://github.com/notofonts/noto-cjk/releases/download/Serif2.003/14_NotoSerifSC.zip"
)
SERIF_ARCHIVE_SHA256 = "c58cd035ab2adb003510846db9ec80c35b1b97755d329486c3a1e88edfe6e98e"


class FontError(Exception):
    """准备内置字体失败。"""


class FontChecksumError(FontError):
    """文件内容与固定的 SHA256 不一致。"""

    def __init__(self, path: Path, expected: str, actual: str) -> None:
        self.path = path
        self.expected = expected
        self.actual = actual
        super().__init__(f"{path} 的 SHA256 不符：期望 {expected}，实际 {actual}")


class FontPackageError(FontError):
    """官方压缩包里缺少需要的文件。"""


@dataclass(frozen=True)
class ArchiveSpec:
    """一份官方发布的区域子集 OTF 压缩包。"""

    key: str
    url: str
    sha256: str
    version: str


@dataclass(frozen=True)
class FontSpec:
    """一个需要安装到 ``assets/fonts`` 的静态 OTF。"""

    filename: str
    sha256: str
    family: str
    weight: str
    archive_key: str


@dataclass(frozen=True)
class FetchResult:
    """单个文件的处理结果。"""

    filename: str
    path: Path
    action: str
    sha256: str


ARCHIVES: dict[str, ArchiveSpec] = {
    "sans": ArchiveSpec(
        key="sans",
        url=SANS_ARCHIVE_URL,
        sha256=SANS_ARCHIVE_SHA256,
        version="Noto Sans CJK 2.004",
    ),
    "serif": ArchiveSpec(
        key="serif",
        url=SERIF_ARCHIVE_URL,
        sha256=SERIF_ARCHIVE_SHA256,
        version="Noto Serif CJK 2.003",
    ),
}

FONTS: tuple[FontSpec, ...] = (
    FontSpec(
        filename="NotoSansSC-Regular.otf",
        sha256="faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9",
        family="Noto Sans SC",
        weight="Regular",
        archive_key="sans",
    ),
    FontSpec(
        filename="NotoSansSC-Bold.otf",
        sha256="c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0",
        family="Noto Sans SC",
        weight="Bold",
        archive_key="sans",
    ),
    FontSpec(
        filename="NotoSerifSC-Regular.otf",
        sha256="e8f396decc1f0963a016a989c3d8852e863d1350996f573860a80767c83a1cd3",
        family="Noto Serif SC",
        weight="Regular",
        archive_key="serif",
    ),
    FontSpec(
        filename="NotoSerifSC-Bold.otf",
        sha256="24693d48bdb9152f0a06b02af625638a1097abd6de4010ebba027f6e82710527",
        family="Noto Serif SC",
        weight="Bold",
        archive_key="serif",
    ),
)

Downloader = Callable[[str, Path], None]


def repo_root() -> Path:
    """返回仓库根目录。"""
    return Path(__file__).resolve().parents[1]


def default_font_dir() -> Path:
    """返回内置字体目录 ``assets/fonts``。"""
    return repo_root() / "assets" / "fonts"


def sha256_bytes(data: bytes) -> str:
    """计算字节串的 SHA256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """计算文件的 SHA256 十六进制摘要。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_to_file(url: str, dest: Path) -> None:
    """把 HTTPS 资源下载到本地文件。"""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        response = urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS)
    except urllib.error.URLError as exc:
        raise FontError(f"下载失败：{url}：{exc}") from exc
    with response:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as handle:
            shutil.copyfileobj(response, handle)


def read_archive_members(archive_path: Path, member_names: set[str]) -> dict[str, bytes]:
    """按文件名（忽略目录）读取压缩包成员。

    只接受调用方点名的成员，避免压缩包里的路径逃出目标目录。
    """
    found: dict[str, bytes] = {}
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            base_name = Path(info.filename).name
            if base_name in member_names and base_name not in found:
                found[base_name] = archive.read(info)
    missing = member_names - set(found)
    if missing:
        joined = "、".join(sorted(missing))
        raise FontPackageError(f"{archive_path} 中缺少文件：{joined}")
    return found


def _matching_file(path: Path, expected_sha256: str) -> bool:
    return path.is_file() and sha256_file(path) == expected_sha256


def _write_verified(path: Path, data: bytes, expected_sha256: str) -> None:
    actual = sha256_bytes(data)
    if actual != expected_sha256:
        raise FontChecksumError(path, expected_sha256, actual)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _require_current_or_raise(path: Path, expected_sha256: str, *, force: bool) -> bool:
    """文件已符合校验和时返回 True。不符且未强制刷新时抛出异常。"""
    if not path.exists():
        return False
    actual = sha256_file(path)
    if actual == expected_sha256 and not force:
        return True
    if actual != expected_sha256 and not force:
        raise FontChecksumError(path, expected_sha256, actual)
    return False


def fetch_fonts(
    dest: Path | None = None,
    *,
    force: bool = False,
    fonts: tuple[FontSpec, ...] = FONTS,
    archives: dict[str, ArchiveSpec] | None = None,
    license_sha256: str = LICENSE_SHA256,
    downloader: Downloader = download_to_file,
) -> list[FetchResult]:
    """准备字体和 OFL 许可文本。

    目标路径上校验和一致的文件视为手工放置或上次下载的结果，直接使用。
    只有缺失的文件才会触发对应压缩包的下载。``force`` 会重新下载并覆盖。
    """
    target = dest if dest is not None else default_font_dir()
    catalog = archives if archives is not None else ARCHIVES
    results: list[FetchResult] = []
    needed_keys: set[str] = set()

    for font in fonts:
        path = target / font.filename
        if _require_current_or_raise(path, font.sha256, force=force):
            logger.info("使用已有字体（SHA256 相符）：%s", path)
            results.append(FetchResult(font.filename, path, "kept", font.sha256))
            continue
        needed_keys.add(font.archive_key)

    license_path = target / LICENSE_FILENAME
    license_ready = _require_current_or_raise(license_path, license_sha256, force=force)
    if license_ready:
        logger.info("使用已有许可文本（SHA256 相符）：%s", license_path)
        results.append(FetchResult(LICENSE_FILENAME, license_path, "kept", license_sha256))
    elif not needed_keys:
        # 字体已齐，只缺许可文本。任一官方包都带有同一份 LICENSE。
        needed_keys.add(next(iter(catalog)))

    payloads: dict[str, dict[str, bytes]] = {}
    if needed_keys:
        with tempfile.TemporaryDirectory(prefix="frpdf-fonts-") as temporary:
            temp_dir = Path(temporary)
            for key in sorted(needed_keys):
                spec = catalog[key]
                archive_path = temp_dir / f"{key}.zip"
                logger.info("下载 %s ：%s", spec.version, spec.url)
                downloader(spec.url, archive_path)
                actual_archive = sha256_file(archive_path)
                if actual_archive != spec.sha256:
                    raise FontChecksumError(archive_path, spec.sha256, actual_archive)
                member_names = {font.filename for font in fonts if font.archive_key == key}
                member_names.add(LICENSE_MEMBER_NAME)
                payloads[key] = read_archive_members(archive_path, member_names)

    for font in fonts:
        path = target / font.filename
        if _matching_file(path, font.sha256) and not force:
            continue
        data = payloads[font.archive_key][font.filename]
        _write_verified(path, data, font.sha256)
        logger.info("已写入字体：%s", path)
        results.append(FetchResult(font.filename, path, "written", font.sha256))

    if not (_matching_file(license_path, license_sha256) and not force):
        license_source = payloads[next(iter(payloads))][LICENSE_MEMBER_NAME]
        _write_verified(license_path, license_source, license_sha256)
        logger.info("已写入许可文本：%s", license_path)
        results.append(FetchResult(LICENSE_FILENAME, license_path, "written", license_sha256))

    return results


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""
    parser = argparse.ArgumentParser(
        description="下载 Noto Sans SC / Noto Serif SC 静态 OTF（Regular、Bold），并校验 SHA256。"
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help="字体目录，默认是仓库里的 assets/fonts",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已有文件，重新下载并覆盖",
    )
    return parser


def configure_stdio() -> None:
    """让 Windows 控制台按 UTF-8 显示中文日志。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            continue


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    configure_stdio()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    try:
        fetch_fonts(args.dest, force=args.force)
    except FontError:
        logger.exception("准备字体失败")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
