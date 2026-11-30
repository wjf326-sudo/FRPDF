"""Load the optional converter dependency when graphical processing needs it."""

from types import ModuleType


class OpenCVUnavailableError(ImportError):
    """OpenCV is missing or cannot be loaded in this environment."""


def require_opencv() -> ModuleType:
    """Load OpenCV or identify the dependency needed to convert the PDF."""
    try:
        import cv2
    except ImportError as error:
        raise OpenCVUnavailableError(
            "此 PDF 的矢量图或旋转图片转换需要可用的 OpenCV（FRPDF 的 word-graphics 可选依赖）。"
        ) from error
    return cv2
