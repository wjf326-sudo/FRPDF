"""阶段 0.5 的撤销状态比较和静态报告。"""

from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageOps


def pixel_delta(expected: bytes, actual: bytes) -> int:
    """统计逐通道不完全相同的像素。两边长度不同时返回 -1。"""
    if expected == actual:
        return 0
    if len(expected) != len(actual) or len(expected) % 3:
        return -1
    changed = 0
    for offset in range(0, len(expected), 3):
        if expected[offset : offset + 3] != actual[offset : offset + 3]:
            changed += 1
    return changed


def save_difference(
    expected: bytes,
    actual: bytes,
    size: tuple[int, int],
    directory: Path,
    stem: str,
) -> list[str]:
    """保存预期、实际和差异图，返回相对于报告目录的路径。"""
    directory.mkdir(parents=True, exist_ok=True)
    old = Image.frombytes("RGB", size, expected)
    new = Image.frombytes("RGB", size, actual)
    mask = ImageChops.difference(old, new).convert("L").point(lambda value: 255 if value else 0)
    diff = ImageOps.colorize(ImageOps.grayscale(old), "#9b9fa6", "#fafafa")
    diff.paste("#cf154b", mask=mask)
    key = hashlib.sha256(stem.encode("utf-8")).hexdigest()[:24]
    paths = []
    for name, image in (("expected", old), ("actual", new), ("diff", diff)):
        path = directory / f"{key}-{name}.png"
        image.save(path, compress_level=2)
        paths.append(f"{directory.name}/{path.name}")
    return paths


def write_report(out_dir: Path, summary: dict[str, Any], sections: list[dict[str, Any]]) -> None:
    """写出阶段 0.5 的单页 HTML 报告。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    notes = "".join(f"<p>{escape(str(note))}</p>" for note in summary.get("notes", []))
    body = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>阶段 0.5 撤销试验</title>
<style>
body {{ font: 16px/1.55 system-ui, "Microsoft YaHei", sans-serif; color: #202a34;
background: #f4f5f3; margin: 0; }}
main {{ max-width: 1180px; margin: auto; padding: 2rem 1rem 4rem; }}
table {{ width: 100%; border-collapse: collapse; background: white; margin: .6rem 0 1.2rem; }}
td, th {{ padding: .4rem .6rem; text-align: left; border-bottom: 1px solid #d6dbdf;
overflow-wrap: anywhere; vertical-align: top; }}
th {{ background: #e8edf0; }}
.pass {{ color: #11623c; }} .fail {{ color: #a61137; }} .info {{ color: #725419; }}
.images {{ display: flex; gap: .65rem; flex-wrap: wrap; }}
figure {{ margin: 0; flex: 1 1 200px; }}
img {{ max-width: 100%; border: 1px solid #d6dadd; }}
</style>
<main>
<h1>阶段 0.5 撤销试验</h1>
{notes}
<p>验收结论：{escape(str(summary.get("conclusion")))}</p>
{"".join(_section(section) for section in sections)}
</main></html>"""
    (out_dir / "index.html").write_text(body, encoding="utf-8")


def _section(section: dict[str, Any]) -> str:
    rows = section.get("rows") or []
    head = "".join(f"<th>{escape(str(name))}</th>" for name in section["columns"])
    body = []
    for row in rows:
        cells = "".join(f"<td>{_cell(row.get(key))}</td>" for key in section["keys"])
        body.append(f"<tr>{cells}</tr>")
        images = row.get("images") or []
        if images:
            figures = ""
            for caption, link in zip(("预期", "实际", "差异"), images, strict=False):
                href = escape(str(link), quote=True)
                figures += (
                    f"<figure><figcaption>{caption}</figcaption>"
                    f'<a href="{href}"><img src="{href}" alt="{caption}"></a></figure>'
                )
            span = len(section["keys"])
            body.append(f'<tr><td colspan="{span}"><div class="images">{figures}</div></td></tr>')
    return (
        f"<h2>{escape(str(section['title']))}</h2>"
        f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"
    )


def _cell(value: object) -> str:
    text = "—" if value is None or value == "" else str(value)
    if text in {"pass", "通过"}:
        return f'<span class="pass">{escape(text)}</span>'
    if text in {"fail", "失败"}:
        return f'<span class="fail">{escape(text)}</span>'
    return escape(text)
