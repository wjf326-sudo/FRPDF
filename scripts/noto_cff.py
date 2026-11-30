"""为 MuPDF TextWriter 准备项目自带的 Noto SC 区域静态 CFF 字体。"""

from __future__ import annotations

from io import BytesIO

from fontTools.ttLib import TTFont


def normalize_noto(data: bytes) -> bytes:
    """让新写入的 Identity-H 字符码能引用正确轮廓。仅用于四份内置源 OTF。"""
    # TextWriter 把 GID 用作 PDF 的 CID。区域子集的原 CID 来自完整 CJK 字体，
    # 与本区域的 GID 不同，直接嵌入时可能选中别的字，子集化后则可能全白。
    with TTFont(BytesIO(data), recalcBBoxes=False, recalcTimestamp=False) as font:
        if "CFF " not in font or font["name"].getDebugName(6) not in {
            "NotoSansSC-Regular",
            "NotoSansSC-Bold",
            "NotoSerifSC-Regular",
            "NotoSerifSC-Bold",
        }:
            raise ValueError("此转换只适用于项目内置的 Noto SC 静态 OTF")
        top = font["CFF "].cff.topDictIndex[0]
        if top.ROS[:2] != ("Adobe", "Identity"):
            raise ValueError("Noto 字体缺少预期的 Adobe Identity CID 字符集")
        # 其他 SFNT 表仍按同一 GID 序列引用轮廓。保持它们为原始二进制表，
        # 仅为 CFF charset 和关联的 CharStrings 索引重编号，不改变字形顺序。
        names = {old: f"cid{i:05}" if i else ".notdef" for i, old in enumerate(top.charset)}
        charstrings = top.CharStrings
        charstrings.charStrings = {
            names[key]: value for key, value in charstrings.charStrings.items()
        }
        top.charset = list(names.values())
        output = BytesIO()
        font.save(output)
        return output.getvalue()
