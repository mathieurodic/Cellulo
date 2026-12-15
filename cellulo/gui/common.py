"""Shared GUI helpers: background tasks with a progress bar, image conversion, printing."""

from __future__ import annotations

import os

import pymupdf
from PIL import Image
from PySide6.QtCore import QMarginsF, QSizeF, QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPageLayout, QPageSize, QPainter
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import QDialog, QMessageBox, QProgressDialog


class Cancelled(Exception):
    pass


class Worker(QThread):
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def _report(self, i, n):
        if self._cancel:
            raise Cancelled()
        self.progress.emit(i, n)

    def run(self):
        try:
            self.done.emit(self._fn(self._report))
        except Cancelled:
            self.failed.emit("")
        except Exception as e:  # reported to the user, never silent
            self.failed.emit(str(e) or e.__class__.__name__)


_active: set[Worker] = set()


def run_task(parent, label: str, fn, on_done, cancellable: bool = False, title: str = "Cellulo"):
    """Run fn(progress) in a thread and show a modal progress dialog."""
    dlg = QProgressDialog(label, "Cancel" if cancellable else None, 0, 0, parent)
    dlg.setWindowTitle(title)
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    w = Worker(fn, parent)
    _active.add(w)

    def progress(i, n):
        dlg.setMaximum(n)
        dlg.setValue(i)

    def finish():
        dlg.close()
        dlg.deleteLater()
        _active.discard(w)

    def ok(result):
        finish()
        on_done(result)

    def ko(msg):
        finish()
        if msg:
            QMessageBox.critical(parent, title, msg)

    w.progress.connect(progress)
    w.done.connect(ok)
    w.failed.connect(ko)
    if cancellable:
        dlg.canceled.connect(w.cancel)
    w.finished.connect(w.deleteLater)
    dlg.show()
    w.start()
    return w


def pil_to_qimage(im: Image.Image) -> QImage:
    if im.mode == "RGBA":
        qi = QImage(im.tobytes(), im.width, im.height, im.width * 4, QImage.Format.Format_RGBA8888)
    else:
        im = im.convert("RGB")
        qi = QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format.Format_RGB888)
    return qi.copy()  # detach from the Python bytes


def open_file(path: str) -> None:
    if os.environ.get("CELLULO_NO_OPEN"):
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def render_pdf_to_printer(path: str, printer: QPrinter, dpi: int = 300) -> int:
    """Draw every page of the PDF 1:1 on the printer (full page, no extra margins); return the page count."""
    with pymupdf.open(path) as doc:
        if len(doc) == 0:
            return 0
        r = doc[0].rect
        size = QPageSize(QSizeF(min(r.width, r.height), max(r.width, r.height)), QPageSize.Unit.Point)
        orient = QPageLayout.Orientation.Landscape if r.width > r.height else QPageLayout.Orientation.Portrait
        printer.setPageLayout(QPageLayout(size, orient, QMarginsF(0, 0, 0, 0)))
        printer.setFullPage(True)
        painter = QPainter()
        if not painter.begin(printer):
            raise RuntimeError("Could not start printing.")
        try:
            res = min(dpi, printer.resolution() or dpi)
            for i, page in enumerate(doc):
                if i:
                    printer.newPage()
                pix = page.get_pixmap(dpi=res, alpha=False)
                qi = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
                painter.drawImage(painter.viewport(), qi)
        finally:
            painter.end()
        return len(doc)


def print_pdf(parent, path: str) -> bool:
    """Ask for a printer, then print the PDF exactly as generated. Return True if it was printed."""
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    dlg = QPrintDialog(printer, parent)
    dlg.setWindowTitle("Print the sheet")
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return False
    try:
        render_pdf_to_printer(path, printer)
    except Exception as e:
        QMessageBox.critical(parent, "Cellulo", f"Printing failed: {e}")
        return False
    return True
