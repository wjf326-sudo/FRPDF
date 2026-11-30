"""Digitally signed documents prompt once before editing."""

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.editor.signature_warning import SignatureWarning
from frpdf.ui.export_options import ExportOptionsDialog
from frpdf.ui.main_window import MainWindow

_SIGNATURE = "<< /Type /Sig /Contents <00010203> /ByteRange [0 42 48 24] >>"


def _fixture(kind: str) -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((36, 40), "Editable text")
        page = pdf.new_page()
        if kind == "none":
            return pdf.tobytes()
        catalog = pdf.pdf_catalog()
        if kind == "flags":
            pdf.xref_set_key(catalog, "AcroForm", "<< /SigFlags 3 /Fields [] >>")
        elif kind == "certification":
            pdf.xref_set_key(catalog, "Perms", f"<< /DocMDP {_SIGNATURE} >>")
        else:
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
            widget.field_name = "Verification signature"
            widget.rect = pymupdf.Rect(30, 40, 240, 130)
            annot = page.add_widget(widget)
            if kind == "nested":
                parent = pdf.get_new_xref()
                pdf.update_object(
                    parent, f"<< /FT /Sig /Kids [{annot.xref} 0 R] /V {_SIGNATURE} >>"
                )
                pdf.xref_set_key(annot.xref, "FT", "null")
                pdf.xref_set_key(annot.xref, "Parent", f"{parent} 0 R")
                pdf.xref_set_key(catalog, "AcroForm/Fields", f"[{parent} 0 R]")
            elif kind != "blank":
                value = {
                    "signed": _SIGNATURE,
                    "empty": _SIGNATURE.replace("00010203", ""),
                    "placeholder": _SIGNATURE.replace("00010203", "00000000"),
                    "malformed": _SIGNATURE.replace("[0 42 48 24]", "[(broken) 42]"),
                }[kind]
                pdf.xref_set_key(annot.xref, "V", value)
        return pdf.tobytes()


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("none", False),
        ("flags", False),
        ("blank", False),
        ("empty", False),
        ("placeholder", False),
        ("malformed", False),
        ("signed", True),
        ("nested", True),
        ("certification", True),
    ],
)
def test_only_populated_signature_values_trigger_warning(kind: str, expected: bool) -> None:
    with PdfDocument.from_bytes(_fixture(kind)) as document:
        assert document.has_signatures is expected
        assert document.revision(0) == 0
        assert not document.is_dirty
        assert not document.can_undo


def test_decline_keeps_document_and_later_acceptance_is_per_open(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    warning = SignatureWarning(parent)
    path = tmp_path / "signed.pdf"
    source = _fixture("signed")
    path.write_bytes(source)
    buttons = QMessageBox.StandardButton
    choices = iter((buttons.No, buttons.Yes, buttons.Yes))
    calls = []

    def ask(
        widget: QWidget,
        title: str,
        message: str,
        offered: QMessageBox.StandardButton,
        default: QMessageBox.StandardButton,
    ) -> QMessageBox.StandardButton:
        assert widget is parent
        assert "签名" in title and "签名失效" in message
        assert offered == buttons.Yes | buttons.No and default == buttons.No
        calls.append(widget)
        return next(choices)

    monkeypatch.setattr(QMessageBox, "warning", ask)
    with PdfDocument.open(path) as document, PdfDocument.from_bytes(_fixture("blank")) as blank:
        assert warning.allow_edit(blank)
        before = document.render(0, 1)
        assert not warning.allow_edit(document)
        assert path.read_bytes() == source
        assert document.render(0, 1) == before
        assert not document.is_dirty and not document.can_undo
        assert warning.allow_edit(document)
        assert warning.allow_edit(document)
        assert len(calls) == 2
    with PdfDocument.open(path) as reopened:
        assert warning.allow_edit(reopened)
    assert len(calls) == 3


@pytest.mark.parametrize(
    "action_name",
    [
        "rotatePagesRightAction",
        "saveAction",
        "exportPdfAction",
        "extractAndRemovePagesAction",
    ],
)
def test_declining_signed_rewrite_prevents_page_edit_and_file_writes(
    action_name: str, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "signed.pdf"
    original = _fixture("signed")
    path.write_bytes(original)
    output = tmp_path / "new.pdf"
    calls: list[str] = []

    def decline(parent: QWidget, title: str, message: str, *buttons: object) -> object:
        calls.append(title)
        assert "签名失效" in message
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "warning", decline)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    monkeypatch.setattr(ExportOptionsDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda widget: widget.set_document(None))
    assert window.open_path(path) and window.document is not None
    document = window.document
    window.view.goto_page(0)
    before = document.render(0, 1)

    action = window.findChild(QAction, action_name)
    assert action is not None and action.isEnabled()
    action.trigger()

    assert calls == ["数字签名将失效"]
    assert path.read_bytes() == original and not output.exists()
    assert document.page_count == 2 and document.render(0, 1) == before
    assert not document.is_dirty and not document.can_undo
