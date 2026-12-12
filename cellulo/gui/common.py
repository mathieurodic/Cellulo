"""Outils communs à l'interface : tâches en arrière-plan avec barre de progression."""

from __future__ import annotations

import os

from PIL import Image
from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QMessageBox, QProgressDialog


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
        except Exception as e:  # remonté à l'utilisateur, jamais silencieux
            self.failed.emit(str(e) or e.__class__.__name__)


_active: set[Worker] = set()


def run_task(parent, label: str, fn, on_done, cancellable: bool = False, title: str = "Cellulo"):
    """Exécute fn(progress) dans un thread ; affiche une barre de progression modale."""
    dlg = QProgressDialog(label, "Annuler" if cancellable else None, 0, 0, parent)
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
    im = im.convert("RGB")
    qi = QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format.Format_RGB888)
    return qi.copy()  # détache des octets Python


def open_file(path: str) -> None:
    if os.environ.get("CELLULO_NO_OPEN"):
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
