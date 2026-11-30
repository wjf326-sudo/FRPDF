"""Generate repeatable large PDFs and benchmark the Windows reader offline."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from random import Random
from statistics import median
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from time import perf_counter, sleep
from typing import BinaryIO
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SEARCH_TEXT = "Benchmark Needle"
_SEARCH_STEP = 11


class _PdfWriter:
    def __init__(self, output: BinaryIO) -> None:
        self.output = output
        self.offsets = [0]
        output.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

    def add(self, contents: bytes, stream: bytes | None = None) -> None:
        number = len(self.offsets)
        self.offsets.append(self.output.tell())
        self.output.write(f"{number} 0 obj\n".encode("ascii"))
        if stream is None:
            self.output.write(contents)
        else:
            self.output.write(contents + f" /Length {len(stream)} >>\nstream\n".encode("ascii"))
            self.output.write(stream)
            self.output.write(b"\nendstream")
        self.output.write(b"\nendobj\n")

    def finish(self) -> None:
        xref = self.output.tell()
        count = len(self.offsets)
        self.output.write(f"xref\n0 {count}\n0000000000 65535 f \n".encode("ascii"))
        for offset in self.offsets[1:]:
            self.output.write(f"{offset:010d} 00000 n \n".encode("ascii"))
        self.output.write(
            f"trailer\n<< /Size {count} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
        )


def write_fixture(path: Path, count: int, *, raster_side: int | None = None) -> None:
    """Write a reproducible PDF in bounded memory using standard font or RGB page content."""
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    reference_stride = 3 if raster_side else 2
    generator = Random(84)
    with NamedTemporaryFile(dir=path.parent, prefix=path.stem, suffix=".tmp", delete=False) as raw:
        temporary = Path(raw.name)
        writer = _PdfWriter(raw)
        writer.add(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{4 + index * reference_stride} 0 R" for index in range(count))
        writer.add(f"<< /Type /Pages /Count {count} /Kids [ {kids} ] >>".encode("ascii"))
        writer.add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        for index in range(count):
            page = 4 + index * reference_stride
            if raster_side:
                resources = f"/XObject << /Scan {page + 2} 0 R >>"
                contents = b"q 576 0 0 576 18 108 cm /Scan Do Q"
            else:
                resources = "/Font << /F 3 0 R >>"
                caption = SEARCH_TEXT if index % _SEARCH_STEP == 0 else "Benchmark Material"
                contents = (
                    f"0.92 0.96 1 rg 20 685 560 80 re f\n"
                    f"0 0 0 rg BT /F 18 Tf 35 735 Td ({caption} page {index + 1}) Tj ET\n"
                    f"0.2 0.4 0.6 RG 35 710 m 510 710 l S"
                ).encode("ascii")
            writer.add(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << {resources} >> /Contents {page + 1} 0 R >>".encode("ascii")
            )
            writer.add(b"<<", contents)
            if raster_side:
                writer.add(
                    (
                        f"<< /Type /XObject /Subtype /Image /Width {raster_side} "
                        f"/Height {raster_side} "
                        "/ColorSpace /DeviceRGB /BitsPerComponent 8"
                    ).encode("ascii"),
                    generator.randbytes(raster_side * raster_side * 3),
                )
        writer.finish()
    temporary.replace(path)


class _ProcessCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("page_fault_count", ctypes.c_ulong),
        ("peak_working_set", ctypes.c_size_t),
        ("working_set", ctypes.c_size_t),
        ("quota_peak_paged_pool", ctypes.c_size_t),
        ("quota_paged_pool", ctypes.c_size_t),
        ("quota_peak_non_paged_pool", ctypes.c_size_t),
        ("quota_non_paged_pool", ctypes.c_size_t),
        ("pagefile_usage", ctypes.c_size_t),
        ("peak_pagefile_usage", ctypes.c_size_t),
        ("private_usage", ctypes.c_size_t),
    ]


class _Measurements:
    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        current_process = kernel.GetCurrentProcess
        current_process.argtypes = ()
        current_process.restype = ctypes.c_void_p
        self._process = current_process()
        self._memory = kernel.K32GetProcessMemoryInfo
        self._memory.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessCounters), ctypes.c_ulong)
        self._memory.restype = ctypes.c_int
        self.phases: dict[str, dict] = {}

    def memory(self) -> dict[str, int]:
        counters = _ProcessCounters()
        counters.cb = ctypes.sizeof(counters)
        if not self._memory(self._process, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return {
            "working_set_bytes": counters.working_set,
            "private_bytes": counters.private_usage,
            "process_peak_working_set_bytes": counters.peak_working_set,
        }

    @contextmanager
    def phase(self, name: str) -> Iterator[dict]:
        start = self.memory()
        samples = [start]
        stopped = Event()

        def sample() -> None:
            while not stopped.wait(0.01):
                samples.append(self.memory())

        sampler = Thread(target=sample, daemon=True)
        sampler.start()
        report: dict = {}
        began = perf_counter()
        try:
            yield report
        finally:
            elapsed = (perf_counter() - began) * 1000
            stopped.set()
            sampler.join()
            end = self.memory()
            samples.append(end)
            report.update(
                elapsed_ms=round(elapsed, 2),
                start=start,
                end=end,
                sampled_peak={key: max(sample[key] for sample in samples) for key in start},
                memory_samples=len(samples),
            )
            self.phases[name] = report


def _wait(app: object, predicate: Callable[[], bool], description: str) -> None:
    # The timeout detects a stalled benchmark and is not a performance threshold.
    deadline = perf_counter() + 120
    while True:
        app.processEvents()
        if predicate():
            return
        if perf_counter() >= deadline:
            raise RuntimeError(f"Timed out waiting for {description}")
        sleep(0.001)


def _benchmark_worker(args: argparse.Namespace) -> dict:
    if os.name != "nt":
        raise RuntimeError("The benchmark worker measures Windows native process memory")
    meter = _Measurements()
    initial = meter.memory()
    with meter.phase("runtime_imports"):
        import pymupdf
        from PySide6 import __version__ as qt_version
        from PySide6.QtCore import QEvent, QObject, QPointF, QSettings
        from PySide6.QtWidgets import QGraphicsPixmapItem, QLineEdit

        import frpdf
        from frpdf.app import create_application
        from frpdf.core import pages
        from frpdf.core.document import PdfDocument
        from frpdf.ui.main_window import MainWindow

    source = Path(frpdf.__file__).resolve()
    if not source.is_relative_to(args.code_root.resolve() / "src"):
        raise RuntimeError(f"Worker loaded unexpected source: {source}")
    work = args.worker_output.parent
    with meter.phase("app_startup"):
        app = create_application()
        window = MainWindow(QSettings(str(work / "settings.ini"), QSettings.Format.IniFormat))
        window.resize(1024, 768)
        window.show()
        app.processEvents()
    view = window.view

    class PaintMonitor(QObject):
        def __init__(self) -> None:
            super().__init__(view)
            self.condition: Callable[[], bool] = lambda: False
            self.observed = False

        def arm(self, condition: Callable[[], bool]) -> None:
            self.observed = False
            self.condition = condition

        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if event.type() == QEvent.Type.Paint and self.condition():
                self.observed = True
            return False

    def raster_available(index: int) -> bool:
        return view.document is not None and any(
            isinstance(item, QGraphicsPixmapItem) and not item.pixmap().isNull()
            for item in view.page_item(index).childItems()
        )

    monitor = PaintMonitor()
    view.viewport().installEventFilter(monitor)

    def painted_page(index: int, action: Callable[[], object]) -> None:
        monitor.arm(lambda: raster_available(index))
        action()
        view.viewport().update()
        _wait(app, lambda: monitor.observed, f"page {index + 1} paint")

    input_path = args.worker_input
    before = input_path.stat()
    with meter.phase("open_pdf"):
        document = PdfDocument.open(input_path)
    try:
        if document.page_count != args.worker_pages or document.is_repaired:
            raise RuntimeError("Generated PDF page count or structure differs from the fixture")
        with meter.phase("first_page_paint") as report:
            monitor.arm(lambda: raster_available(0))
            started = perf_counter()
            window.set_document(document)
            report["layout_ms"] = round((perf_counter() - started) * 1000, 2)
            _wait(app, lambda: monitor.observed, "first page raster and paint event")
        with meter.phase("warm_page_render_144dpi") as report:
            first = document.render(0, 2.0)
            report["raster_size"] = [first.width, first.height]
        with meter.phase("middle_page_jump") as report:
            middle = document.page_count // 2
            painted_page(middle, lambda: view.goto_page(middle))
            report["page"] = middle + 1

        with meter.phase("viewport_scroll") as report:
            bar = view.verticalScrollBar()
            latencies = []
            visited = {view.page_index}
            for _ in range(args.scroll_steps):
                target = min(bar.value() + max(bar.pageStep() // 2, 1), bar.maximum())
                if target == bar.value():
                    break
                started = perf_counter()
                bar.setValue(target)
                index = view.page_index
                painted_page(index, lambda: None)
                latencies.append(round((perf_counter() - started) * 1000, 2))
                visited.add(index)
            report.update(step_ms=latencies, visited_pages=len(visited))

        with meter.phase("spread_page_jumps") as report:
            latencies = []
            for index in range(0, document.page_count, max(document.page_count // 8, 1)):
                started = perf_counter()
                painted_page(index, lambda page=index: view.goto_page(page))
                latencies.append(round((perf_counter() - started) * 1000, 2))
            report["step_ms"] = latencies

        painted_page(0, lambda: view.goto_page(0))
        find = window.findChild(QObject, "findToolbar")
        search_box = find.findChild(QLineEdit, "findInput")
        find.open_find()
        with meter.phase("search_all_pages") as report:
            started = perf_counter()
            search_box.setText(SEARCH_TEXT)
            first_hit = None
            while find._scanning():
                # Drive the actual incremental Qt timer; keep its discovery timestamps.
                app.processEvents()
                if first_hit is None and find._results:
                    first_hit = round((perf_counter() - started) * 1000, 2)
                if perf_counter() - started >= 120:
                    raise RuntimeError("Timed out waiting for the search to scan every page")
                sleep(0.001)
            if len(find._results) != args.worker_hits or find._failed:
                raise RuntimeError("Search results differ from the known generated fixture")
            report.update(matches=len(find._results), first_hit_ms=first_hit)
        find.close_find()

        if args.worker_hits:
            with meter.phase("first_text_draft_paint") as report:
                point = QPointF(45, 48)
                block = view.text_at(0, point)
                if block is None or not block.editable:
                    raise RuntimeError("Expected editable text in first fixture page")
                monitor.arm(lambda: window.text_editing.editor is not None)
                window.text_editing.open_block(block, point)
                _wait(app, lambda: monitor.observed, "first editable draft paint")
                report["opened"] = True
            window.text_editing.cancel()

        if args.edit_save and args.worker_hits:
            target = document.page_count // 2
            with meter.phase("structural_rotation"):
                pages.rotate(document, (target,), 90)
                if document.page_size(target) != (792.0, 612.0) or not document.can_undo:
                    raise RuntimeError("Structural rotation or history is incorrect")
            with meter.phase("save_rotated_copy") as report:
                copy = document.save_as(work / "rotated-copy.pdf")
                report["output_bytes"] = copy.stat().st_size
            with PdfDocument.open(copy) as reopened:
                if reopened.page_count != args.worker_pages or reopened.page_size(target) != (
                    792.0,
                    612.0,
                ):
                    raise RuntimeError("Saved copy did not preserve page count and rotation")
    finally:
        with meter.phase("close_pdf"):
            view.viewport().removeEventFilter(monitor)
            window.set_document(None)
            window.close()
            app.processEvents()
            if not document.is_closed:
                document.close()
    after = input_path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("Source fixture changed during benchmarking")
    return {
        "fixture": str(input_path),
        "fixture_bytes": before.st_size,
        "pages": args.worker_pages,
        "source_unchanged": True,
        "source_module": str(source),
        "process_id": os.getpid(),
        "pymupdf": pymupdf.__version__,
        "pyside6": qt_version,
        "viewport": [1024, 768],
        "qt_platform": app.platformName(),
        "dpi": view.logicalDpiX(),
        "dpr": view.devicePixelRatioF(),
        "initial_memory": initial,
        "phases": meter.phases,
    }


def _run_worker(args: argparse.Namespace, fixture: Path, pages: int, hits: int, work: Path) -> dict:
    work.mkdir(parents=True)
    output = work / "result.json"
    process_env = os.environ.copy()
    process_env.pop("PYTHONHOME", None)
    paths = [
        path
        for path in os.environ.get("PYTHONPATH", "").split(os.pathsep)
        if path and Path(path).resolve() not in {ROOT, ROOT / "src"}
    ]
    process_env.update(
        PYTHONPATH=os.pathsep.join([str(args.code_root / "src"), *paths]),
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        QT_QPA_PLATFORM="offscreen",
        QT_SCALE_FACTOR="1",
        QT_FONT_DPI="96",
        LOCALAPPDATA=str(work),
        TEMP=str(work),
        TMP=str(work),
    )
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--code-root",
        str(args.code_root),
        "--worker-input",
        str(fixture),
        "--worker-output",
        str(output),
        "--worker-pages",
        str(pages),
        "--worker-hits",
        str(hits),
        "--scroll-steps",
        str(args.scroll_steps),
    ]
    if args.edit_save:
        command.append("--edit-save")
    log = work / "worker.log"
    with log.open("wb") as stream:
        result = subprocess.run(
            command,
            cwd=work,
            env=process_env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=300,
        )
    if result.returncode:
        raise RuntimeError(f"Benchmark exited {result.returncode}. See {log}")
    return json.loads(output.read_text(encoding="utf-8"))


def _summary(records: list[dict]) -> dict:
    names = records[0]["phases"].keys()
    return {
        name: {
            "median_total_ms": round(
                median(row["phases"][name]["elapsed_ms"] for row in records), 2
            ),
            "max_sampled_private_bytes": max(
                row["phases"][name]["sampled_peak"]["private_bytes"] for row in records
            ),
            "max_sampled_working_set_bytes": max(
                row["phases"][name]["sampled_peak"]["working_set_bytes"] for row in records
            ),
        }
        for name in names
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/m8/m84")
    parser.add_argument(
        "--code-root", type=Path, default=ROOT, help="checkout or frozen source copy"
    )
    parser.add_argument("--label", default="working", help="suffix for the report filename")
    parser.add_argument("--runs", type=int, default=1, help="fresh process repetitions per fixture")
    parser.add_argument("--fixtures-only", action="store_true")
    parser.add_argument("--text-pages", type=int, default=1_000)
    parser.add_argument("--raster-pages", type=int, default=128)
    parser.add_argument("--raster-side", type=int, default=1_140)
    parser.add_argument("--scroll-steps", type=int, default=24)
    parser.add_argument(
        "--edit-save", action="store_true", help="rotate and save a copy of the text PDF"
    )
    parser.add_argument("--worker-input", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-pages", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--worker-hits", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.text_pages, args.raster_pages, args.raster_side, args.runs, args.scroll_steps) <= 0:
        parser.error("page counts, raster side, repetition count and scroll steps must be positive")
    args.code_root = args.code_root.resolve()
    if args.worker_input:
        args.worker_output.write_text(
            json.dumps(_benchmark_worker(args), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return 0
    if not args.label or not all(
        character.isalnum() or character in "_-" for character in args.label
    ):
        parser.error("label must contain only letters, numbers, hyphens or underscores")
    output = args.output.resolve()
    fixtures = output / "fixtures"
    text_pdf = fixtures / f"text-{args.text_pages}.pdf"
    write_fixture(text_pdf, args.text_pages)
    raster_name = (
        "raster-500mb.pdf"
        if (args.raster_pages, args.raster_side) == (128, 1140)
        else (f"raster-{args.raster_pages}x{args.raster_side}.pdf")
    )
    raster_pdf = fixtures / raster_name
    write_fixture(raster_pdf, args.raster_pages, raster_side=args.raster_side)
    if args.fixtures_only:
        return 0
    execution = output / f"{args.label}-{uuid4().hex[:8]}"
    cases = (
        ("text", text_pdf, args.text_pages, (args.text_pages - 1) // _SEARCH_STEP + 1),
        ("raster", raster_pdf, args.raster_pages, 0),
    )
    samples = {}
    for name, fixture, pages, hits in cases:
        records = [
            _run_worker(args, fixture, pages, hits, execution / f"{name}-{index + 1}")
            for index in range(args.runs)
        ]
        samples[name] = {"source": str(fixture), "runs": records, "summary": _summary(records)}
    report = output / f"benchmark-{args.label}.json"
    result = {
        "source_checkout": str(args.code_root),
        "fresh_processes_per_fixture": args.runs,
        "python": sys.version.split()[0],
        "os_filesystem_cache": "not flushed",
        "page_paint": "Qt offscreen widget paint dispatch, not monitor presentation",
        "memory_sampling_interval_ms": 10,
        "viewport_scroll_steps_requested": args.scroll_steps,
        "fixtures": samples,
    }
    report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.stdout.write(str(report) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
