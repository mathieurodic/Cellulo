"""Sequence (or blank frames) -> grid sheet: source, settings, live preview, PDF export and printing."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from .. import sheet, sources
from . import common
from .common import open_file, run_task


class PixmapLabel(QLabel):
    """Shows a pixmap scaled to the available area, keeping its proportions."""

    def __init__(self, min_size: QSize = QSize(240, 240)):
        super().__init__()
        self._pm: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(min_size)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background:#3a3a3a; color:#ddd;")

    def set_pixmap(self, pm: QPixmap | None):
        self._pm = pm
        self._refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._refresh()

    def _refresh(self):
        if self._pm is None:
            self.setPixmap(QPixmap())
            return
        self.setPixmap(self._pm.scaled(self.size() - QSize(12, 12), Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation))


class ColorButton(QPushButton):
    changed = Signal()

    def __init__(self, rgb, title: str = "Colour"):
        super().__init__()
        self._rgb = tuple(rgb)
        self._title = title
        self.setFixedWidth(70)
        self.clicked.connect(self._pick)
        self._paint()

    def rgb(self):
        return self._rgb

    def set_rgb(self, rgb):
        self._rgb = tuple(rgb)
        self._paint()

    def _paint(self):
        r, g, b = self._rgb
        self.setStyleSheet(f"background: rgb({r},{g},{b}); border:1px solid #555; min-height:20px;")

    def _pick(self):
        c = QColorDialog.getColor(QColor(*self._rgb), self, self._title)
        if c.isValid():
            self._rgb = (c.red(), c.green(), c.blue())
            self._paint()
            self.changed.emit()


class SheetPage(QWidget):
    """Two flavours: from a source sequence (blank=False) or from empty cells (blank=True)."""

    back = Signal()

    def __init__(self, settings: dict, blank: bool = False):
        super().__init__()
        self.settings = settings
        self.blank = blank
        self._key = "blank_sheet" if blank else "sheet"
        self.opts = sheet.SheetOptions.from_dict(settings.get(self._key))
        if blank and self._key not in settings:
            self.opts.cols, self.opts.rows = 4, 2
        src = settings.get("sheet_source", {})
        bl = settings.get("blank", {})
        self.seq: sources.Sequence | None = None
        self.src_path: Path | None = None
        self.page_idx = 0
        self._loading = False
        self.print_fn = common.print_pdf          # replaceable (tests)

        # --- left panel -----------------------------------------------------------------
        self.btn_dir = QPushButton("Image folder…")
        self.btn_file = QPushButton("Archive or video…")
        self.lbl_src = QLabel("No source chosen")
        self.lbl_src.setWordWrap(True)
        self.sp_fps = QDoubleSpinBox()
        self.sp_fps.setRange(0.1, 120)
        self.sp_fps.setDecimals(2)
        self.sp_fps.setValue(float(src.get("fps", 8)))
        self.sp_fps.setSuffix(" fps")
        self.sp_fps.setToolTip("Extraction rate (videos only)")
        self.sp_max = QSpinBox()
        self.sp_max.setRange(1, 5000)
        self.sp_max.setValue(int(src.get("max_images", 200)))
        self.sp_max.setToolTip("Safety net: longer sequences are truncated")

        self.sp_count = QSpinBox()
        self.sp_count.setRange(1, 2000)
        self.sp_count.setValue(int(bl.get("count", 24)))
        self.sp_ratio = QDoubleSpinBox()
        self.sp_ratio.setRange(0.2, 6)
        self.sp_ratio.setDecimals(3)
        self.sp_ratio.setSingleStep(0.01)
        self.sp_ratio.setValue(float(bl.get("ratio", 16 / 9)))
        self.sp_ratio.setToolTip("Width / height of a cell (16:9 = 1.778, 4:3 = 1.333, 1:1 = 1)")

        if blank:
            g_src = QGroupBox("Frames")
            f = QFormLayout(g_src)
            f.addRow("Number of frames", self.sp_count)
            f.addRow("Cell ratio (W/H)", self.sp_ratio)
        else:
            g_src = QGroupBox("Source")
            f = QFormLayout(g_src)
            row = QHBoxLayout()
            row.addWidget(self.btn_dir)
            row.addWidget(self.btn_file)
            f.addRow(row)
            f.addRow(self.lbl_src)
            f.addRow("Video extraction", self.sp_fps)
            f.addRow("Max. images", self.sp_max)

        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 30)
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 30)
        self.color = ColorButton(self.opts.color, "Grid colour")
        self.sp_lw = QDoubleSpinBox()
        self.sp_lw.setRange(0.1, 5)
        self.sp_lw.setSingleStep(0.1)
        self.sp_lw.setSuffix(" pt")
        g_grid = QGroupBox("Grid")
        f = QFormLayout(g_grid)
        row = QHBoxLayout()
        row.addWidget(self.sp_cols)
        row.addWidget(QLabel("×"))
        row.addWidget(self.sp_rows)
        f.addRow("Columns × rows", row)
        f.addRow("Colour", self.color)
        f.addRow("Line width", self.sp_lw)

        self.chk_num = QCheckBox("Number the cells")
        self.sp_font = QDoubleSpinBox()
        self.sp_font.setRange(3, 40)
        self.sp_font.setSuffix(" pt")
        self.sp_font.setToolTip("Monospaced font, top-left corner of the cell")
        g_num = QGroupBox("Numbers")
        f = QFormLayout(g_num)
        f.addRow(self.chk_num)
        f.addRow("Font size", self.sp_font)

        self.cb_paper = QComboBox()
        self.cb_paper.addItems(list(sheet.PAPERS_MM))
        self.cb_orient = QComboBox()
        for label, val in (("Automatic", "auto"), ("Portrait", "portrait"), ("Landscape", "landscape")):
            self.cb_orient.addItem(label, val)
        self.sp_margin = QDoubleSpinBox()
        self.sp_margin.setRange(0, 50)
        self.sp_margin.setSuffix(" mm")
        self.chk_footer = QCheckBox("Settings in the footer")
        self.chk_footer.setToolTip("Prints \"columns×rows, ratio\" under the grid: handy when re-scanning")
        g_page = QGroupBox("Page")
        f = QFormLayout(g_page)
        f.addRow("Format", self.cb_paper)
        f.addRow("Orientation", self.cb_orient)
        f.addRow("Margins", self.sp_margin)
        f.addRow(self.chk_footer)

        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        self.btn_pdf = QPushButton("Generate PDF…")
        self.btn_pdf.setDefault(True)
        self.btn_print = QPushButton("Print…")
        self.btn_print.setToolTip("Generates a temporary PDF, then prints exactly that PDF")
        self.btn_back = QPushButton("← Home")

        left = QVBoxLayout()
        for w in (g_src, g_grid, g_num, g_page):
            left.addWidget(w)
        left.addWidget(self.lbl_info)
        left.addStretch(1)
        left.addWidget(self.btn_pdf)
        left.addWidget(self.btn_print)
        left.addWidget(self.btn_back)
        left_w = QWidget()
        left_w.setLayout(left)
        left_w.setFixedWidth(300)

        # --- preview -----------------------------------------------------------------------
        self.preview = PixmapLabel()
        self.btn_prev = QPushButton("◀")
        self.btn_next = QPushButton("▶")
        self.lbl_page = QLabel("")
        self.lbl_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav = QHBoxLayout()
        nav.addStretch(1)
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.lbl_page)
        nav.addWidget(self.btn_next)
        nav.addStretch(1)
        right = QVBoxLayout()
        right.addWidget(self.preview, 1)
        right.addLayout(nav)

        lay = QHBoxLayout(self)
        lay.addWidget(left_w)
        lay.addLayout(right, 1)

        self._set_controls_from_opts()

        # --- signals --------------------------------------------------------------------------
        self.render_timer = QTimer(self, singleShot=True, interval=120)
        self.render_timer.timeout.connect(self._render)
        self.reload_timer = QTimer(self, singleShot=True, interval=700)
        self.reload_timer.timeout.connect(self._reload)

        for w in (self.sp_cols, self.sp_rows, self.sp_lw, self.sp_font, self.sp_margin,
                  self.sp_count, self.sp_ratio):
            w.valueChanged.connect(self._opts_changed)
        for w in (self.chk_num, self.chk_footer):
            w.toggled.connect(self._opts_changed)
        for w in (self.cb_paper, self.cb_orient):
            w.currentIndexChanged.connect(self._opts_changed)
        self.color.changed.connect(self._opts_changed)
        self.sp_fps.valueChanged.connect(self._source_params_changed)
        self.sp_max.valueChanged.connect(self._source_params_changed)
        self.btn_dir.clicked.connect(self._choose_dir)
        self.btn_file.clicked.connect(self._choose_file)
        self.btn_prev.clicked.connect(lambda: self._goto(self.page_idx - 1))
        self.btn_next.clicked.connect(lambda: self._goto(self.page_idx + 1))
        self.btn_pdf.clicked.connect(self._generate)
        self.btn_print.clicked.connect(self._print)
        self.btn_back.clicked.connect(self.back.emit)
        self._update_info()
        self._render()

    # --- what is on the sheet -------------------------------------------------------------------
    def _frames(self) -> list:
        if self.blank:
            return [None] * self.sp_count.value()
        return list(self.seq.frames) if self.seq else []

    def _ratio(self) -> float:
        return self.sp_ratio.value() if self.blank else (self.seq.ratio if self.seq else 16 / 9)

    def _ready(self) -> bool:
        return self.blank or self.seq is not None

    # --- settings ---------------------------------------------------------------------------------
    def _set_controls_from_opts(self):
        o = self.opts
        widgets = (self.sp_cols, self.sp_rows, self.sp_lw, self.sp_font, self.sp_margin,
                   self.chk_num, self.chk_footer, self.cb_paper, self.cb_orient)
        for w in widgets:
            w.blockSignals(True)
        self.sp_cols.setValue(o.cols)
        self.sp_rows.setValue(o.rows)
        self.sp_lw.setValue(o.line_width)
        self.sp_font.setValue(o.font_size)
        self.sp_margin.setValue(o.margin_mm)
        self.chk_num.setChecked(o.numbers)
        self.chk_footer.setChecked(o.footer)
        self.cb_paper.setCurrentText(o.paper)
        self.cb_orient.setCurrentIndex(max(0, self.cb_orient.findData(o.orientation)))
        for w in widgets:
            w.blockSignals(False)
        self.sp_font.setEnabled(o.numbers)

    def _read_opts(self):
        o = self.opts
        o.cols, o.rows = self.sp_cols.value(), self.sp_rows.value()
        o.line_width = self.sp_lw.value()
        o.font_size = self.sp_font.value()
        o.margin_mm = self.sp_margin.value()
        o.numbers = self.chk_num.isChecked()
        o.footer = self.chk_footer.isChecked()
        o.paper = self.cb_paper.currentText()
        o.orientation = self.cb_orient.currentData()
        o.color = self.color.rgb()
        self.sp_font.setEnabled(o.numbers)

    def _opts_changed(self, *_):
        self._read_opts()
        self._update_info()
        self.render_timer.start()

    def _source_params_changed(self, *_):
        if self.src_path is not None:
            self.reload_timer.start()

    def save_settings(self):
        self._read_opts()
        self.settings[self._key] = self.opts.to_dict()
        if self.blank:
            self.settings["blank"] = {"count": self.sp_count.value(), "ratio": self.sp_ratio.value()}
        else:
            self.settings["sheet_source"] = {"fps": self.sp_fps.value(), "max_images": self.sp_max.value()}

    # --- source -----------------------------------------------------------------------------------
    def _choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Image folder", self.settings.get("last_dir", ""))
        if d:
            self._set_source(Path(d))

    def _choose_file(self):
        f, _ = QFileDialog.getOpenFileName(
            self, "Archive or video", self.settings.get("last_dir", ""),
            "Archives and videos (*.zip *.cbz *.tar *.tar.gz *.tgz *.tar.bz2 *.tar.xz "
            "*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.gif *.mpg *.mpeg);;All files (*)")
        if f:
            self._set_source(Path(f))

    def _set_source(self, p: Path):
        self.src_path = p
        self.settings["last_dir"] = str(p.parent)
        self._reload()

    def _reload(self):
        if self.src_path is None or self._loading:
            return
        self._loading = True
        path, fps, mx = self.src_path, self.sp_fps.value(), self.sp_max.value()

        def done(seq):
            self._loading = False
            if self.seq:
                self.seq.cleanup()
            self.seq = seq
            self.page_idx = 0
            self.lbl_src.setText(f"{seq.description}\n{len(seq.frames)} image(s), ratio {seq.ratio:.3f}")
            self._update_info()
            self._render()

        w = run_task(self, "Loading the sequence…",
                     lambda progress: sources.load_sequence(path, fps, mx, progress), done)
        w.failed.connect(lambda msg: setattr(self, "_loading", False))

    def _update_info(self):
        if not self._ready():
            self.lbl_info.setText("Choose an image folder, an archive or a video.")
            for b in (self.btn_pdf, self.btn_print, self.btn_prev, self.btn_next):
                b.setEnabled(False)
            self.lbl_page.setText("")
            return
        o, n = self.opts, len(self._frames())
        pages = sheet.pages_needed(n, o)
        text = f"{n} frame(s) → {pages} page(s) of {o.cols}×{o.rows}."
        unused = pages * o.per_page - n
        if unused:
            text += f"\n{unused} unused cell(s) will be crossed out."
        try:
            lay = sheet.compute_layout(o, self._ratio())
            text += f"\nCell: {lay.cw / sheet.MM:.0f} × {lay.ch / sheet.MM:.0f} mm ({lay.orientation})."
        except ValueError as e:
            text += f"\n{e}"
        if not self.blank and self.seq and self.seq.truncated:
            text += (f"\n⚠ Sequence truncated to {n} images (\"Max. images\" limit). "
                     "Raise it, or lower the extraction fps.")
        self.lbl_info.setText(text)
        self.btn_pdf.setEnabled(True)
        self.btn_print.setEnabled(True)
        self.page_idx = min(self.page_idx, max(0, pages - 1))
        self.lbl_page.setText(f"Page {self.page_idx + 1} / {pages}")
        self.btn_prev.setEnabled(self.page_idx > 0)
        self.btn_next.setEnabled(self.page_idx < pages - 1)

    def _goto(self, idx: int):
        self.page_idx = idx
        self._update_info()
        self._render()

    def _render(self):
        if not self._ready():
            self.preview.set_pixmap(None)
            return
        try:
            png = sheet.render_page_png(self._frames(), self.opts, self._ratio(), self.page_idx)
        except ValueError as e:
            self.preview.set_pixmap(None)
            self.preview.setText(str(e))
            return
        pm = QPixmap()
        pm.loadFromData(png)
        self.preview.set_pixmap(pm)

    # --- export and printing -------------------------------------------------------------------------
    def _snapshot(self):
        """Everything needed to build the PDF, copied so the UI can keep changing meanwhile."""
        return (self._frames(), sheet.SheetOptions.from_dict(self.opts.to_dict()), self._ratio())

    def _generate(self):
        if not self._ready():
            return
        stem = "blank-sheet" if self.blank else f"{self.src_path.stem}-sheet"
        default = str(Path(self.settings.get("last_out_dir", Path.home())) / f"{stem}.pdf")
        out, _ = QFileDialog.getSaveFileName(self, "Save the sheet", default, "PDF (*.pdf)")
        if not out:
            return
        if not out.lower().endswith(".pdf"):
            out += ".pdf"
        self.settings["last_out_dir"] = str(Path(out).parent)
        frames, opts, ratio = self._snapshot()
        run_task(self, "Generating the PDF…",
                 lambda progress: sheet.build_pdf(frames, opts, ratio, Path(out), progress),
                 lambda n_pages: open_file(out), cancellable=True)

    def _print(self):
        """Build a temporary PDF, then print that very file, so paper = PDF."""
        if not self._ready():
            return
        fd, tmp = tempfile.mkstemp(prefix="cellulo-print-", suffix=".pdf")
        os.close(fd)
        frames, opts, ratio = self._snapshot()

        def done(_):
            try:
                self.print_fn(self, tmp)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        def failed_cleanup(_msg):
            try:
                os.remove(tmp)
            except OSError:
                pass

        w = run_task(self, "Preparing the PDF to print…",
                     lambda progress: sheet.build_pdf(frames, opts, ratio, Path(tmp), progress),
                     done, cancellable=True)
        w.failed.connect(failed_cleanup)

    def cleanup(self):
        if self.seq:
            self.seq.cleanup()
            self.seq = None
