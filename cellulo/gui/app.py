"""Fenêtre principale de Cellulo."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QLabel, QMainWindow, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from .. import __version__, store
from .scan_page import ScanPage
from .sheet_page import SheetPage


class HomePage(QWidget):
    def __init__(self):
        super().__init__()
        title = QLabel("Cellulo")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size:42px; font-weight:600;")
        sub = QLabel("De l'animation au papier, et du papier à l'animation")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("color:#888; font-size:15px;")
        self.btn_sheet = QPushButton("Séquence  →  damier imprimable\nimages, archive ou vidéo vers PDF")
        self.btn_scan = QPushButton("Damier scanné  →  animation\nPDF ou images scannées vers vidéo / images")
        for b in (self.btn_sheet, self.btn_scan):
            b.setMinimumHeight(86)
            b.setMinimumWidth(420)
            b.setStyleSheet("font-size:16px; padding:12px;")
        lay = QVBoxLayout(self)
        lay.addStretch(2)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(30)
        for b in (self.btn_sheet, self.btn_scan):
            lay.addWidget(b, alignment=Qt.AlignmentFlag.AlignCenter)
        lay.addStretch(3)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Cellulo {__version__}")
        self.resize(1180, 780)
        self.settings = store.load_settings()
        self.home = HomePage()
        self.sheet_page = SheetPage(self.settings)
        self.scan_page = ScanPage(self.settings)
        self.stack = QStackedWidget()
        for w in (self.home, self.sheet_page, self.scan_page):
            self.stack.addWidget(w)
        self.setCentralWidget(self.stack)

        self.home.btn_sheet.clicked.connect(lambda: self.stack.setCurrentWidget(self.sheet_page))
        self.home.btn_scan.clicked.connect(self._open_scan)
        self.sheet_page.back.connect(self._home)
        self.scan_page.back.connect(self._home)

    def _open_scan(self):
        self.stack.setCurrentWidget(self.scan_page)
        self.scan_page.start()

    def _home(self):
        self.stack.setCurrentWidget(self.home)

    def closeEvent(self, e):
        self.sheet_page.save_settings()
        self.scan_page.cleanup()
        store.save_settings(self.settings)
        self.sheet_page.cleanup()
        super().closeEvent(e)


def main(argv=None) -> int:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Cellulo")
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
