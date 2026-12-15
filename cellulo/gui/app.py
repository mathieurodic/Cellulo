"""Cellulo main window."""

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
        sub = QLabel("From animation to paper, and from paper back to animation")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("color:#888; font-size:15px;")
        self.btn_sheet = QPushButton("Sequence  →  printable sheet\nimages, archive or video to PDF")
        self.btn_scan = QPushButton("Scanned sheet  →  animation\nscanned PDF or images to video / frames")
        self.btn_blank = QPushButton("Blank sheet  →  draw on paper\nan empty numbered grid, to animate from scratch")
        for b in (self.btn_sheet, self.btn_scan, self.btn_blank):
            b.setMinimumHeight(86)
            b.setMinimumWidth(460)
            b.setStyleSheet("font-size:16px; padding:12px;")
        lay = QVBoxLayout(self)
        lay.addStretch(2)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(30)
        for b in (self.btn_sheet, self.btn_scan, self.btn_blank):
            lay.addWidget(b, alignment=Qt.AlignmentFlag.AlignCenter)
        lay.addStretch(3)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Cellulo {__version__}")
        self.resize(1260, 820)
        self.settings = store.load_settings()
        self.home = HomePage()
        self.sheet_page = SheetPage(self.settings)
        self.blank_page = SheetPage(self.settings, blank=True)
        self.scan_page = ScanPage(self.settings)
        self.stack = QStackedWidget()
        for w in (self.home, self.sheet_page, self.scan_page, self.blank_page):
            self.stack.addWidget(w)
        self.setCentralWidget(self.stack)

        self.home.btn_sheet.clicked.connect(lambda: self.stack.setCurrentWidget(self.sheet_page))
        self.home.btn_blank.clicked.connect(lambda: self.stack.setCurrentWidget(self.blank_page))
        self.home.btn_scan.clicked.connect(self._open_scan)
        for page in (self.sheet_page, self.blank_page, self.scan_page):
            page.back.connect(self._home)

    def _open_scan(self):
        self.stack.setCurrentWidget(self.scan_page)
        self.scan_page.start()

    def _home(self):
        self.stack.setCurrentWidget(self.home)

    def closeEvent(self, e):
        self.sheet_page.save_settings()
        self.blank_page.save_settings()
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
