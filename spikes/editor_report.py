"""阶段 0.6 的静态对照报告。"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any


def write_report(out_dir: Path, summary: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    """写出两个宽度的换行和行尾误差。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    notes = "".join(f"<p>{escape(str(note))}</p>" for note in summary.get("notes", []))
    sections = "".join(_case(case) for case in cases)
    body = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>阶段 0.6 编辑器一致性</title>
<style>
body {{ font: 16px/1.55 system-ui, "Microsoft YaHei", sans-serif; color: #202a34;
background: #f4f5f3; margin: 0; }}
main {{ max-width: 1180px; margin: auto; padding: 2rem 1rem 4rem; }}
table {{ width: 100%; border-collapse: collapse; background: white; }}
td, th {{ padding: .4rem .55rem; text-align: left; border-bottom: 1px solid #d6dbdf;
overflow-wrap: anywhere; }}
th {{ background: #e8edf0; }}
.pass {{ color: #11623c; }} .fail {{ color: #a61137; }}
img {{ max-width: 100%; border: 1px solid #d6dadd; }}
.pair {{ display: flex; gap: 1rem; flex-wrap: wrap; }}
figure {{ margin: 0; flex: 1 1 280px; }}
</style>
<main>
<h1>阶段 0.6 编辑器一致性试验</h1>
<p>{escape(str(summary.get("conclusion")))}</p>
{notes}
<p>Python {escape(str(summary.get("python")))}，Qt {escape(str(summary.get("qt")))}，
PySide6 {escape(str(summary.get("pyside")))}，PyMuPDF {escape(str(summary.get("pymupdf")))}，
MuPDF {escape(str(summary.get("mupdf")))}，逻辑 DPI {escape(str(summary.get("logical_dpi")))}。</p>
<p>最大相对误差 {_num(summary.get("max_relative_error"))}%，
宽度 {escape(str(summary.get("max_width")))} pt，第 {escape(str(summary.get("max_line")))} 行。</p>
{sections}
</main></html>"""
    (out_dir / "index.html").write_text(body, encoding="utf-8")


def _case(case: dict[str, Any]) -> str:
    status = "通过" if case["status"] == "pass" else "失败"
    rows = "".join(_row(line) for line in case["lines"])
    images = case.get("images") or []
    figures = ""
    for caption, name in zip(("Qt 预览", "PDF 渲染"), images, strict=False):
        href = escape(str(name), quote=True)
        figures += (
            f"<figure><figcaption>{caption}</figcaption>"
            f'<a href="{href}"><img src="{href}" alt="{caption}"></a></figure>'
        )
    return f"""<h2><span class="{escape(case["status"])}">{status}</span>
宽度 {case["width"]:.0f} pt，{case["line_count"]} 行</h2>
<p>{escape(str(case.get("reason") or ""))}
<a href="{escape(case["pdf"], quote=True)}">打开试验 PDF</a></p>
<div class="pair">{figures}</div>
<table><thead><tr>
<th>行</th><th>文本</th><th>Qt 行首</th><th>PDF 行首</th><th>Qt 基线</th><th>PDF 基线</th>
<th>Qt 行尾</th><th>PDF 行尾</th><th>绝对误差 pt</th><th>相对误差 %</th>
</tr></thead><tbody>{rows}</tbody></table>"""


def _row(line: dict[str, Any]) -> str:
    mark = "pass" if line["ok"] else "fail"
    return (
        "<tr>"
        f"<td>{line['line']}</td>"
        f"<td>{escape(str(line['text']))}</td>"
        f"<td>{_num(line['qt_start'])}</td>"
        f"<td>{_num(line['pdf_start'])}</td>"
        f"<td>{_num(line['qt_baseline'])}</td>"
        f"<td>{_num(line['pdf_baseline'])}</td>"
        f"<td>{_num(line['qt_end'])}</td>"
        f"<td>{_num(line['pdf_end'])}</td>"
        f"<td>{_num(line['absolute_pt'])}</td>"
        f'<td class="{mark}">{_num(line["relative_percent"])}</td>'
        "</tr>"
    )


def _num(value: object) -> str:
    if not isinstance(value, int | float):
        return "—"
    return format(float(value), ".16g")
