"""Scanned grid sheet -> animation: files, grid alignment page by page, cutout, preview and export."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton,
                               QRadioButton, QScrollArea, QSlider, QSpinBox, QStackedWidget,
                               QVBoxLayout, QWidget)

from .. import cutout, extract, playback, store
from .. import ffmpeg as ff
from ..extract import Grid, PageRef, Params
from ..sources import natural_key
from .common import open_file, pil_to_qimage, run_task
from .sheet_page import ColorButton, PixmapLabel

DISPLAY_MAX = 3000  # max size (px) of the image shown in the editor

BACKGROUNDS = {"checker": "checker", "white": (255, 255, 255), "black": (0, 0, 0), "green": (0, 177, 64)}

# ProjectSettings that are saved with the project (besides files, grids and turns)
_SAVED = ("cols", "rows", "ratio", "inset", "total", "fps", "numbers", "font_px", "hide_numbers", "number_pt",
          "bg_remove", "bg_tol", "bg_soft", "paper", "crop", "crop_pad", "playback", "view_bg")
_RESTORED = tuple(k for k in _SAVED if k not in ("cols", "rows", "ratio"))


# --------------------------------------------------------------------------- model
@dataclass
class ScanProject:
    files: list[str]
    cols: int = 3
    rows: int = 2
    ratio: float = 16 / 9
    inset: float = 0.02
    total: int = 0
    fps: float = 12.0
    numbers: bool = True          # numbers drawn on the alignment view
    font_px: int = 14
    hide_numbers: bool = False    # paint over the printed numbers in the output
    number_pt: float = 8.0
    bg_remove: bool = False
    bg_tol: float = 12.0
    bg_soft: float = 8.0
    paper: tuple | None = None
    crop: bool = False
    crop_pad: float = 3.0
    playback: str = "loop"
    view_bg: str = "checker"
    grids: list = field(default_factory=list)  # list[Grid | None]
    turns: list = field(default_factory=list)  # quarter turns per page (0/90/180/270)

    def params(self) -> Params:
        return Params(self.cols, self.rows, self.ratio, self.inset, self.total, self.hide_numbers,
                      self.number_pt, self.bg_remove, self.bg_tol, self.bg_soft, self.paper, self.crop,
                      self.crop_pad)

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in _SAVED}
        d["paper"] = list(self.paper) if self.paper else None
        d["files"] = self.files
        d["grids"] = [g.to_dict() if g else None for g in self.grids]
        d["turns"] = self.turns
        return d

    def restore(self, d: dict, n_pages: int) -> None:
        """Take over the settings of a saved project (only if the geometry matches)."""
        if (d.get("cols"), d.get("rows")) != (self.cols, self.rows) \
                or abs(float(d.get("ratio", 0)) - self.ratio) > 1e-6:
            return
        for k in _RESTORED:
            if k in d:
                setattr(self, k, d[k])
        self.paper = tuple(self.paper) if self.paper else None
        self.total = int(d.get("total", 0))
        saved, turns = d.get("grids", []), d.get("turns", [])
        if len(saved) == n_pages:
            try:
                self.grids = [Grid.from_dict(g) if g else None for g in saved]
                if len(turns) == n_pages:
                    self.turns = [int(t) % 360 for t in turns]
            except (KeyError, TypeError, ValueError):
                self.grids = []


# --------------------------------------------------------------------------- 1. input dialog
class InputDialog(QDialog):
    FILTER = "Scans (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp);;All files (*)"

    def __init__(self, parent, defaults: dict, files: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Scanned sheet → animation")
        self.setMinimumWidth(540)
        self.pages: list[PageRef] = []
        self.last_dir = defaults.get("last_dir", "")

        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 30)
        self.sp_cols.setValue(int(defaults.get("cols", 3)))
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 30)
        self.sp_rows.setValue(int(defaults.get("rows", 2)))
        self.sp_ratio = QDoubleSpinBox()
        self.sp_ratio.setRange(0.1, 10)
        self.sp_ratio.setDecimals(3)
        self.sp_ratio.setSingleStep(0.01)
        self.sp_ratio.setValue(float(defaults.get("ratio", 16 / 9)))
        self.sp_ratio.setToolTip("Width / height of a cell. Cellulo prints it in the footer of the sheets "
                                 "it generates (e.g. 16:9 = 1.778).")

        self.lst = QListWidget()
        self.lst.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for f in files or []:
            self.lst.addItem(f)
        b_add, b_del = QPushButton("Add…"), QPushButton("Remove")
        b_up, b_down = QPushButton("▲"), QPushButton("▼")
        b_add.clicked.connect(self._add)
        b_del.clicked.connect(self._remove)
        b_up.clicked.connect(lambda: self._move(-1))
        b_down.clicked.connect(lambda: self._move(1))
        side = QVBoxLayout()
        for b in (b_add, b_del, b_up, b_down):
            side.addWidget(b)
        side.addStretch(1)
        files_row = QHBoxLayout()
        files_row.addWidget(self.lst, 1)
        files_row.addLayout(side)

        form = QFormLayout()
        dims = QHBoxLayout()
        dims.addWidget(self.sp_cols)
        dims.addWidget(QLabel("×"))
        dims.addWidget(self.sp_rows)
        dims.addStretch(1)
        form.addRow("Grid (columns × rows)", dims)
        form.addRow("Cell ratio (W/H)", self.sp_ratio)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._validate)
        self.buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("Scans (PDF with one image per page, or image files), in page order:"))
        lay.addLayout(files_row, 1)
        lay.addWidget(self.buttons)

    def files(self) -> list[str]:
        return [self.lst.item(i).text() for i in range(self.lst.count())]

    def _add(self):
        names, _ = QFileDialog.getOpenFileNames(self, "Add scans", self.last_dir, self.FILTER)
        if names:
            self.last_dir = str(Path(names[0]).parent)
            for n in sorted(names, key=lambda s: natural_key(Path(s).name)):
                self.lst.addItem(n)

    def _remove(self):
        for it in self.lst.selectedItems():
            self.lst.takeItem(self.lst.row(it))

    def _move(self, d: int):
        rows = sorted(self.lst.row(i) for i in self.lst.selectedItems())
        if not rows or (d < 0 and rows[0] == 0) or (d > 0 and rows[-1] == self.lst.count() - 1):
            return
        for r in (rows if d < 0 else reversed(rows)):
            it = self.lst.takeItem(r)
            self.lst.insertItem(r + d, it)
            it.setSelected(True)

    def _validate(self):
        files = self.files()
        if not files:
            QMessageBox.warning(self, "Cellulo", "Add at least one file.")
            return
        try:
            self.pages = extract.expand_inputs(files)
        except extract.ScanInputError as e:
            shown = "\n".join(e.problems[:12])
            if e.rasterizable:
                ans = QMessageBox.question(
                    self, "Not a plain scan",
                    f"Some PDF pages are not plain scans (one image per page):\n\n{shown}\n\n"
                    "Rasterize them at 300 dpi and use them anyway?\n"
                    "(Handy for a sheet colored on a tablet, or to test with a PDF generated by Cellulo.)")
                if ans == QMessageBox.StandardButton.Yes:
                    try:
                        self.pages = extract.expand_inputs(files, rasterize=True)
                    except extract.ScanInputError as e2:
                        QMessageBox.warning(self, "Files rejected", "\n".join(e2.problems[:12]))
                        return
                    self.accept()
                return
            QMessageBox.warning(self, "Files rejected", shown)
            return
        self.accept()


# --------------------------------------------------------------------------- 2. grid editor
class GridView(QWidget):
    """Scanned page in black and white + red grid.

    Tools (chosen by the radio buttons): dragging with the left button moves, rotates or zooms the grid.
    Shortcuts always available: right-drag = rotate, wheel = fine zoom (Shift: faster),
    Ctrl+wheel = zoom the view, middle-drag = pan the view, arrows = 1 px.
    """

    gridChanged = Signal()
    TOOLS = {"move": Qt.CursorShape.SizeAllCursor, "rot": Qt.CursorShape.CrossCursor,
             "zoom": Qt.CursorShape.SizeVerCursor}

    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.image: QImage | None = None
        self.size_px = (1, 1)
        self.grid: Grid | None = None
        self.params = Params(3, 2, 16 / 9)
        self.first_index = 0
        self.total = 0
        self.show_numbers = True
        self.font_px = 14
        self.tool = "move"
        self.z = 1.0
        self.pan = QPointF(0, 0)
        self._mode: str | None = None
        self._last = QPointF()
        self._ang = 0.0
        self._anchor = QPointF()
        self.setCursor(self.TOOLS["move"])

    def set_tool(self, tool: str):
        self.tool = tool
        self.setCursor(self.TOOLS[tool])

    # --- state ---------------------------------------------------------------------
    def set_page(self, image: QImage | None, size_px, grid: Grid | None, first_index: int):
        self.image, self.size_px, self.grid, self.first_index = image, size_px, grid, first_index
        self.fit()

    def fit(self):
        w, h = self.size_px
        self.z = min(self.width() / w, self.height() / h) * 0.97
        self.pan = QPointF((self.width() - w * self.z) / 2, (self.height() - h * self.z) / 2)
        self.update()

    def _t(self) -> QTransform:
        return QTransform().translate(self.pan.x(), self.pan.y()).scale(self.z, self.z)

    def _to_img(self, pos: QPointF) -> QPointF:
        inv, _ = self._t().inverted()
        return inv.map(pos)

    # --- drawing -----------------------------------------------------------------------
    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(45, 45, 45))
        if self.image is None or self.grid is None:
            return
        w, h = self.size_px
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setTransform(self._t())
        p.drawImage(QRectF(0, 0, w, h), self.image)

        g, prm = self.grid, self.params
        cw, ch = g.cell_w, g.cell_w / prm.ratio
        x0, y0 = -prm.cols * cw / 2, -prm.rows * ch / 2
        p.translate(g.cx, g.cy)
        p.rotate(g.angle)

        # cells beyond the total number of frames: tinted
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 0, 0, 50))
        for k in range(prm.cols * prm.rows):
            if self.first_index + k >= self.total:
                p.drawRect(QRectF(x0 + (k % prm.cols) * cw, y0 + (k // prm.cols) * ch, cw, ch))

        # cropped inner margin (orange dashes)
        if prm.inset > 0:
            pen = QPen(QColor(255, 170, 0, 200))
            pen.setCosmetic(True)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for k in range(prm.cols * prm.rows):
                p.drawRect(QRectF(x0 + (k % prm.cols) * cw + cw * prm.inset,
                                  y0 + (k // prm.cols) * ch + ch * prm.inset,
                                  cw * (1 - 2 * prm.inset), ch * (1 - 2 * prm.inset)))

        # red grid
        pen = QPen(QColor(255, 20, 20))
        pen.setCosmetic(True)
        pen.setWidthF(1.6)
        p.setPen(pen)
        for i in range(prm.cols + 1):
            p.drawLine(QPointF(x0 + i * cw, y0), QPointF(x0 + i * cw, y0 + prm.rows * ch))
        for j in range(prm.rows + 1):
            p.drawLine(QPointF(x0, y0 + j * ch), QPointF(x0 + prm.cols * cw, y0 + j * ch))

        # numbers (same order as the extraction), monospaced, top-left corner
        if self.show_numbers:
            wt = p.worldTransform()
            anchors = [(self.first_index + k + 1,
                        wt.map(QPointF(x0 + (k % prm.cols) * cw, y0 + (k // prm.cols) * ch)))
                       for k in range(prm.cols * prm.rows)]
            p.resetTransform()
            f = QFont("Monospace")
            f.setStyleHint(QFont.StyleHint.TypeWriter)
            f.setPixelSize(self.font_px)
            p.setFont(f)
            p.setPen(QColor(255, 20, 20))
            for n, pt in anchors:
                p.drawText(QPointF(pt.x() + 3, pt.y() + self.font_px), str(n))

    # --- interaction ----------------------------------------------------------------------
    def mousePressEvent(self, e):
        if self.grid is None:
            return
        self.setFocus()
        b = e.button()
        self._last = e.position()
        q = self._to_img(e.position())
        if b == Qt.MouseButton.LeftButton:
            self._mode = self.tool
        elif b == Qt.MouseButton.RightButton:
            self._mode = "rot"
        elif b == Qt.MouseButton.MiddleButton:
            self._mode = "pan"
        else:
            return
        if self._mode == "rot":
            self._ang = math.atan2(q.y() - self.grid.cy, q.x() - self.grid.cx)
        elif self._mode == "zoom":
            self._anchor = q

    def mouseMoveEvent(self, e):
        if self.grid is None or self._mode is None:
            return
        g, pos = self.grid, e.position()
        if self._mode == "move":
            a, b = self._to_img(self._last), self._to_img(pos)
            g.cx += b.x() - a.x()
            g.cy += b.y() - a.y()
        elif self._mode == "rot":
            q = self._to_img(pos)
            ang = math.atan2(q.y() - g.cy, q.x() - g.cx)
            d = (ang - self._ang + math.pi) % (2 * math.pi) - math.pi
            g.angle += math.degrees(d)
            self._ang = ang
        elif self._mode == "zoom":                     # drag up = bigger, pinned on the press point
            self._zoom_grid(math.exp(-(pos.y() - self._last.y()) * 0.004), self._anchor)
            self._last = pos
            return
        elif self._mode == "pan":
            self.pan += pos - self._last
        self._last = pos
        self.update()
        if self._mode != "pan":
            self.gridChanged.emit()

    def mouseReleaseEvent(self, _):
        self._mode = None

    def wheelEvent(self, e):
        notches = e.angleDelta().y() / 120
        if notches == 0:
            return
        mods = e.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:      # zoom the view around the cursor
            f = 1.15 ** notches
            old = self._to_img(e.position())
            self.z *= f
            self.pan = e.position() - QPointF(old.x() * self.z, old.y() * self.z)
            self.update()
        elif self.grid is not None:                          # zoom the grid, very fine
            step = 1.05 if mods & Qt.KeyboardModifier.ShiftModifier else 1.005
            self._zoom_grid(step ** notches, self._to_img(e.position()))
        e.accept()

    def _zoom_grid(self, f: float, about: QPointF | None = None):
        g = self.grid
        about = about or QPointF(g.cx, g.cy)
        g.cell_w = max(5.0, g.cell_w * f)
        g.cx = about.x() + (g.cx - about.x()) * f
        g.cy = about.y() + (g.cy - about.y()) * f
        self.update()
        self.gridChanged.emit()

    def keyPressEvent(self, e):
        if self.grid is None:
            return super().keyPressEvent(e)
        k, mods = e.key(), e.modifiers()
        big = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        dirs = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if k not in dirs:
            return super().keyPressEvent(e)
        dx, dy = dirs[k]
        g = self.grid
        if ctrl and dx:                       # Ctrl+left/right: fine rotation
            g.angle += dx * (0.5 if big else 0.05)
        elif ctrl and dy:                     # Ctrl+up/down: fine zoom
            self._zoom_grid(1.0 + (-dy) * (0.01 if big else 0.001))
            return
        else:                                 # arrows: 1 px (Shift: 10 px)
            n = 10 if big else 1
            g.cx += dx * n
            g.cy += dy * n
        self.update()
        self.gridChanged.emit()


class GridEditor(QWidget):
    toPreview = Signal()
    editFiles = Signal()
    back = Signal()
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.project: ScanProject | None = None
        self.pages: list[PageRef] = []
        self.idx = 0
        self._cache: dict[int, tuple[QImage, tuple[int, int]]] = {}
        self._full: tuple | None = None          # (page index, turn, PIL image) of the last full-size load

        self.view = GridView()
        self.view.gridChanged.connect(self.changed)
        self.view.gridChanged.connect(self._schedule_cell_preview)

        # --- top bar -----------------------------------------------------------------
        self.btn_prev, self.btn_next = QPushButton("◀"), QPushButton("▶")
        self.lbl_page = QLabel("")
        self.btn_rl, self.btn_rr = QPushButton("⟲ 90°"), QPushButton("⟳ 90°")
        for b in (self.btn_rl, self.btn_rr):
            b.setToolTip("Turn the scanned page by a quarter turn (sheet scanned sideways)")
        self.btn_copy = QPushButton("Copy previous page's grid")
        self.btn_reset = QPushButton("Reset")
        self.btn_fit = QPushButton("Fit view")
        top = QHBoxLayout()
        for w in (self.btn_prev, self.lbl_page, self.btn_next, self.btn_rl, self.btn_rr,
                  self.btn_copy, self.btn_reset, self.btn_fit):
            top.addWidget(w)
        top.addStretch(1)

        # --- sidebar -----------------------------------------------------------------
        self.rb_move, self.rb_rot, self.rb_zoom = (QRadioButton("Position"), QRadioButton("Rotation"),
                                                   QRadioButton("Zoom"))
        self.rb_move.setChecked(True)
        self.tools = QButtonGroup(self)
        for rb, tool in ((self.rb_move, "move"), (self.rb_rot, "rot"), (self.rb_zoom, "zoom")):
            self.tools.addButton(rb)
            rb.toggled.connect(lambda on, t=tool: on and self.view.set_tool(t))
        self.rb_move.setToolTip("Drag to move the grid")
        self.rb_rot.setToolTip("Drag around the grid centre to rotate it")
        self.rb_zoom.setToolTip("Drag up / down to enlarge / shrink the grid (pinned on the point you grab)")
        g_tool = QGroupBox("Grid editing (left-drag)")
        row = QHBoxLayout(g_tool)
        for rb in (self.rb_move, self.rb_rot, self.rb_zoom):
            row.addWidget(rb)

        self.sp_total = QSpinBox()
        self.sp_total.setToolTip("Number of useful frames: later cells are ignored (tinted).")
        self.sp_inset = QDoubleSpinBox()
        self.sp_inset.setRange(0, 25)
        self.sp_inset.setSingleStep(0.5)
        self.sp_inset.setSuffix(" %")
        self.sp_inset.setToolTip("Margin cropped inside every cell (to leave out the grid lines).")
        self.sp_ratio = QDoubleSpinBox()
        self.sp_ratio.setRange(0.1, 10)
        self.sp_ratio.setDecimals(3)
        self.sp_ratio.setSingleStep(0.01)
        self.chk_num = QCheckBox("Show numbers")
        self.sp_font = QSpinBox()
        self.sp_font.setRange(6, 60)
        self.sp_font.setSuffix(" px")
        g_cells = QGroupBox("Cells")
        f = QFormLayout(g_cells)
        f.addRow("Total frames", self.sp_total)
        f.addRow("Inner margin", self.sp_inset)
        f.addRow("Cell ratio (W/H)", self.sp_ratio)
        r = QHBoxLayout()
        r.addWidget(self.chk_num)
        r.addWidget(self.sp_font)
        f.addRow(r)

        self.chk_hide = QCheckBox("Hide the printed numbers")
        self.chk_hide.setToolTip("Paints over the number printed in the corner of each cell")
        self.sp_npt = QDoubleSpinBox()
        self.sp_npt.setRange(3, 40)
        self.sp_npt.setSuffix(" pt")
        self.sp_npt.setToolTip("Font size the numbers were printed with (Numbers › Font size when generating)")
        g_hide = QGroupBox("Printed numbers")
        f = QFormLayout(g_hide)
        f.addRow(self.chk_hide)
        f.addRow("Printed font size", self.sp_npt)

        self.chk_bg = QCheckBox("Remove the paper (transparent)")
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setRange(0, 60)
        self.sp_tol.setSuffix(" %")
        self.sp_tol.setToolTip("How far from the paper colour a pixel may be and still count as paper")
        self.sp_soft = QDoubleSpinBox()
        self.sp_soft.setRange(0, 60)
        self.sp_soft.setSuffix(" %")
        self.sp_soft.setToolTip("Width of the soft edge between paper and drawing")
        self.chk_auto = QCheckBox("Paper colour: auto")
        self.chk_auto.setToolTip("Estimated for each cell; untick to pick one (the picker has a screen pipette)")
        self.btn_paper = ColorButton((255, 255, 255), "Paper colour")
        self.chk_crop = QCheckBox("Crop to the subject")
        self.chk_crop.setToolTip("Crops every frame to the box that contains the drawing in ALL frames, "
                                 "so the motion is preserved")
        self.sp_pad = QDoubleSpinBox()
        self.sp_pad.setRange(0, 50)
        self.sp_pad.setSuffix(" %")
        g_cut = QGroupBox("Cutout")
        f = QFormLayout(g_cut)
        f.addRow(self.chk_bg)
        f.addRow("Tolerance", self.sp_tol)
        f.addRow("Softness", self.sp_soft)
        r = QHBoxLayout()
        r.addWidget(self.chk_auto)
        r.addWidget(self.btn_paper)
        f.addRow(r)
        f.addRow(self.chk_crop)
        f.addRow("Crop padding", self.sp_pad)

        self.sp_pcell = QSpinBox()
        self.sp_pcell.setMinimum(1)
        self.lbl_cell = PixmapLabel(QSize(200, 120))
        self.lbl_cell.setFixedHeight(150)
        g_prev = QGroupBox("Cell preview")
        v = QVBoxLayout(g_prev)
        r = QHBoxLayout()
        r.addWidget(QLabel("Cell #"))
        r.addWidget(self.sp_pcell)
        r.addStretch(1)
        v.addLayout(r)
        v.addWidget(self.lbl_cell)

        side = QVBoxLayout()
        for w in (g_tool, g_cells, g_hide, g_cut, g_prev):
            side.addWidget(w)
        side.addStretch(1)
        side_w = QWidget()
        side_w.setLayout(side)
        scroll = QScrollArea()
        scroll.setWidget(side_w)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(320)

        # --- bottom bar -----------------------------------------------------------------
        self.btn_files = QPushButton("Files…")
        self.btn_home = QPushButton("← Home")
        self.btn_next_step = QPushButton("Animation preview →")
        self.btn_next_step.setDefault(True)
        hint = QLabel("Wheel: fine zoom (Shift: fast) · Right-drag: rotate · Ctrl+wheel: zoom the view · "
                      "Middle-drag: pan the view · Arrows: 1 px")
        hint.setStyleSheet("color:#888;")
        hint.setWordWrap(True)
        bottom = QHBoxLayout()
        bottom.addWidget(self.btn_home)
        bottom.addWidget(self.btn_files)
        bottom.addWidget(hint, 1)
        bottom.addWidget(self.btn_next_step)

        mid = QHBoxLayout()
        mid.addWidget(self.view, 1)
        mid.addWidget(scroll)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(mid, 1)
        lay.addLayout(bottom)

        # --- signals ----------------------------------------------------------------------
        self._cell_timer = QTimer(self, singleShot=True, interval=150)
        self._cell_timer.timeout.connect(self._update_cell_preview)
        self.btn_prev.clicked.connect(lambda: self.show_page(self.idx - 1))
        self.btn_next.clicked.connect(lambda: self.show_page(self.idx + 1))
        self.btn_copy.clicked.connect(self._copy_prev)
        self.btn_reset.clicked.connect(self._reset)
        self.btn_rl.clicked.connect(lambda: self._turn(-90))
        self.btn_rr.clicked.connect(lambda: self._turn(90))
        self.btn_fit.clicked.connect(self.view.fit)
        self.btn_files.clicked.connect(self.editFiles.emit)
        self.btn_home.clicked.connect(self.back.emit)
        self.btn_next_step.clicked.connect(self.toPreview.emit)
        for w in (self.sp_total, self.sp_inset, self.sp_font, self.sp_npt, self.sp_tol, self.sp_soft,
                  self.sp_pad):
            w.valueChanged.connect(self._params_changed)
        for w in (self.chk_num, self.chk_hide, self.chk_bg, self.chk_auto, self.chk_crop):
            w.toggled.connect(self._params_changed)
        self.btn_paper.changed.connect(self._params_changed)
        self.sp_ratio.valueChanged.connect(self._ratio_changed)
        self.sp_pcell.valueChanged.connect(self._schedule_cell_preview)

    # --- loading ---------------------------------------------------------------------------
    def set_project(self, project: ScanProject, pages: list[PageRef]):
        self.project, self.pages, self._cache, self._full = project, pages, {}, None
        n = len(pages)
        if len(project.grids) != n:
            project.grids = [None] * n
        if len(project.turns) != n:
            project.turns = [0] * n
        for ref, t in zip(pages, project.turns):
            ref.turn = t
        cap = n * project.cols * project.rows
        project.total = cap if project.total <= 0 else min(project.total, cap)
        ws = (self.sp_total, self.sp_inset, self.sp_ratio, self.chk_num, self.sp_font, self.chk_hide,
              self.sp_npt, self.chk_bg, self.sp_tol, self.sp_soft, self.chk_auto, self.chk_crop,
              self.sp_pad, self.sp_pcell)
        for w in ws:
            w.blockSignals(True)
        self.sp_total.setRange(1, cap)
        self.sp_total.setValue(project.total)
        self.sp_pcell.setRange(1, project.total)
        self.sp_inset.setValue(project.inset * 100)
        self.sp_ratio.setValue(project.ratio)
        self.chk_num.setChecked(project.numbers)
        self.sp_font.setValue(project.font_px)
        self.chk_hide.setChecked(project.hide_numbers)
        self.sp_npt.setValue(project.number_pt)
        self.chk_bg.setChecked(project.bg_remove)
        self.sp_tol.setValue(project.bg_tol)
        self.sp_soft.setValue(project.bg_soft)
        self.chk_auto.setChecked(project.paper is None)
        self.btn_paper.set_rgb(project.paper or (255, 255, 255))
        self.chk_crop.setChecked(project.crop)
        self.sp_pad.setValue(project.crop_pad)
        for w in ws:
            w.blockSignals(False)
        self._sync_enabled()
        self.show_page(0)

    def _sync_enabled(self):
        self.sp_font.setEnabled(self.chk_num.isChecked())
        self.sp_npt.setEnabled(self.chk_hide.isChecked())
        bg = self.chk_bg.isChecked()
        for w in (self.sp_tol, self.sp_soft, self.chk_auto):
            w.setEnabled(bg or self.chk_crop.isChecked())
        self.btn_paper.setEnabled((bg or self.chk_crop.isChecked()) and not self.chk_auto.isChecked())
        self.sp_pad.setEnabled(self.chk_crop.isChecked())

    def _display(self, i: int):
        if i not in self._cache:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                im = self.pages[i].load()
                size = im.size
                g = im.convert("L")
                self._full = (i, self.pages[i].turn, im)      # keep the full-size image for cell previews
                f = min(1.0, DISPLAY_MAX / max(size))
                if f < 1:
                    g = g.resize((max(1, round(size[0] * f)), max(1, round(size[1] * f))), Image.BILINEAR)
                qi = QImage(g.tobytes(), g.width, g.height, g.width, QImage.Format.Format_Grayscale8).copy()
                self._cache[i] = (qi, size)
            finally:
                QApplication.restoreOverrideCursor()
        return self._cache[i]

    def _full_image(self, i: int) -> Image.Image:
        if self._full is None or self._full[0] != i or self._full[1] != self.pages[i].turn:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._full = (i, self.pages[i].turn, self.pages[i].load())
            finally:
                QApplication.restoreOverrideCursor()
        return self._full[2]

    def show_page(self, i: int, fresh: bool = False):
        if not self.pages or not 0 <= i < len(self.pages):
            return
        prj = self.project
        self.idx = i
        qi, size = self._display(i)
        if prj.grids[i] is None:          # new page: start from the previous page's grid
            prev = next((prj.grids[j] for j in range(i - 1, -1, -1) if prj.grids[j]), None)
            if prev is not None and not fresh and self._pages_same_size(i - 1, i, size):
                prj.grids[i] = prev.copy()
            else:
                prj.grids[i] = extract.default_grid(size[0], size[1], prj.params())
        per = prj.cols * prj.rows
        v = self.view
        v.params, v.total = prj.params(), prj.total
        v.show_numbers, v.font_px = prj.numbers, prj.font_px
        v.set_page(qi, size, prj.grids[i], i * per)
        n = len(self.pages)
        self.lbl_page.setText(f"  Page {i + 1} / {n} — {self.pages[i].label}  ")
        self.btn_prev.setEnabled(i > 0)
        self.btn_next.setEnabled(i < n - 1)
        self.btn_copy.setEnabled(i > 0)
        self.changed.emit()
        self._schedule_cell_preview()

    def _pages_same_size(self, a: int, b: int, size_b) -> bool:
        ca = self._cache.get(a)
        return ca is not None and ca[1] == size_b

    # --- actions -------------------------------------------------------------------------------
    def _copy_prev(self):
        prj, i = self.project, self.idx
        if i > 0 and prj.grids[i - 1] is not None:
            prj.grids[i] = prj.grids[i - 1].copy()
            self.view.grid = prj.grids[i]
            self.view.update()
            self.changed.emit()
            self._schedule_cell_preview()

    def _turn(self, delta: int):
        """Turn the current page by a quarter turn; its grid starts again from the default grid."""
        prj, i = self.project, self.idx
        ref = self.pages[i]
        ref.turn = (ref.turn + delta) % 360
        prj.turns[i] = ref.turn
        prj.grids[i] = None
        self._cache.pop(i, None)
        self._full = None
        self.show_page(i, fresh=True)

    def _reset(self):
        prj, i = self.project, self.idx
        size = self._display(i)[1]
        prj.grids[i] = extract.default_grid(size[0], size[1], prj.params())
        self.view.grid = prj.grids[i]
        self.view.update()
        self.changed.emit()
        self._schedule_cell_preview()

    def _params_changed(self, *_):
        prj = self.project
        if prj is None:
            return
        prj.total = self.sp_total.value()
        prj.inset = self.sp_inset.value() / 100
        prj.numbers = self.chk_num.isChecked()
        prj.font_px = self.sp_font.value()
        prj.hide_numbers = self.chk_hide.isChecked()
        prj.number_pt = self.sp_npt.value()
        prj.bg_remove = self.chk_bg.isChecked()
        prj.bg_tol = self.sp_tol.value()
        prj.bg_soft = self.sp_soft.value()
        prj.paper = None if self.chk_auto.isChecked() else tuple(self.btn_paper.rgb())
        prj.crop = self.chk_crop.isChecked()
        prj.crop_pad = self.sp_pad.value()
        self.sp_pcell.setMaximum(max(1, prj.total))
        self._sync_enabled()
        v = self.view
        v.params, v.total, v.show_numbers, v.font_px = prj.params(), prj.total, prj.numbers, prj.font_px
        v.update()
        self.changed.emit()
        self._schedule_cell_preview()

    def _ratio_changed(self, *_):
        prj = self.project
        if prj is None:
            return
        prj.ratio = self.sp_ratio.value()   # cell width is kept, only its height changes
        self.view.params = prj.params()
        self.view.update()
        self.changed.emit()
        self._schedule_cell_preview()

    # --- cell preview ---------------------------------------------------------------------------
    def _schedule_cell_preview(self, *_):
        self._cell_timer.start()

    def _update_cell_preview(self):
        prj = self.project
        if prj is None or not self.pages:
            return
        n = self.sp_pcell.value()
        per = prj.cols * prj.rows
        pi, k = (n - 1) // per, (n - 1) % per
        if pi >= len(self.pages):
            self.lbl_cell.set_pixmap(None)
            return
        img = self._full_image(pi)
        prm = prj.params()
        g = prj.grids[pi] or extract.default_grid(img.width, img.height, prm)
        cell = extract.process_cell(img, g, prm, k % prj.cols, k // prj.cols, n)
        self.lbl_cell.set_pixmap(QPixmap.fromImage(pil_to_qimage(cutout.flatten(cell, "checker"))))


# --------------------------------------------------------------------------- 3. animation preview
class AnimPreview(QWidget):
    back = Signal()

    def __init__(self):
        super().__init__()
        self.frames: list[Image.Image] = []
        self.qframes: list[QImage] = []
        self.order: list[int] = []
        self.i = 0
        self.settings: dict = {}

        self.screen = PixmapLabel()
        self.btn_play = QPushButton("⏸ Pause")
        self.btn_prev, self.btn_next = QPushButton("◀ Frame"), QPushButton("Frame ▶")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.lbl = QLabel("")
        self.sp_fps = QDoubleSpinBox()
        self.sp_fps.setRange(0.5, 60)
        self.sp_fps.setDecimals(1)
        self.sp_fps.setSuffix(" fps")
        self.cb_mode = QComboBox()
        for label, key in (("Play once", "once"), ("Loop", "loop"), ("Ping-pong", "pingpong")):
            self.cb_mode.addItem(label, key)
        self.cb_mode.setCurrentIndex(1)
        self.cb_bg = QComboBox()
        for label, key in (("Checkerboard", "checker"), ("White", "white"), ("Black", "black"),
                           ("Green screen", "green")):
            self.cb_bg.addItem(label, key)
        self.cb_fmt = QComboBox()
        for key, (label, _, _) in ff.FORMATS.items():
            self.cb_fmt.addItem(label, key)
        self.lbl_note = QLabel("")
        self.lbl_note.setStyleSheet("color:#888;")
        self.btn_export = QPushButton("Export…")
        self.btn_back = QPushButton("← Back to alignment")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

        row1 = QHBoxLayout()
        for w in (self.btn_play, self.btn_prev, self.btn_next):
            row1.addWidget(w)
        row1.addWidget(self.slider, 1)
        row1.addWidget(self.lbl)
        row2 = QHBoxLayout()
        row2.addWidget(self.btn_back)
        row2.addStretch(1)
        row2.addWidget(QLabel("Speed"))
        row2.addWidget(self.sp_fps)
        row2.addWidget(self.cb_mode)
        row2.addWidget(QLabel("Background"))
        row2.addWidget(self.cb_bg)
        row3 = QHBoxLayout()
        row3.addWidget(self.lbl_note, 1)
        row3.addWidget(self.cb_fmt)
        row3.addWidget(self.btn_export)
        lay = QVBoxLayout(self)
        lay.addWidget(self.screen, 1)
        lay.addLayout(row1)
        lay.addLayout(row2)
        lay.addLayout(row3)

        self.btn_play.clicked.connect(self.toggle)
        self.btn_prev.clicked.connect(lambda: self.step(-1))
        self.btn_next.clicked.connect(lambda: self.step(1))
        self.slider.valueChanged.connect(self._slide)
        self.sp_fps.valueChanged.connect(self._fps_changed)
        self.cb_mode.currentIndexChanged.connect(self._mode_changed)
        self.cb_bg.currentIndexChanged.connect(self._bg_changed)
        self.cb_fmt.currentIndexChanged.connect(self._update_note)
        self.btn_export.clicked.connect(self._export)
        self.btn_back.clicked.connect(self.back.emit)

    # --- content ------------------------------------------------------------------------------
    def mode(self) -> str:
        return self.cb_mode.currentData()

    def bg_key(self) -> str:
        return self.cb_bg.currentData()

    def fps(self) -> float:
        return self.sp_fps.value()

    def has_alpha(self) -> bool:
        return any(f.mode == "RGBA" for f in self.frames)

    def set_frames(self, frames: list[Image.Image], fps: float, mode: str = "loop", bg: str = "checker"):
        self.frames = frames
        for cb, val in ((self.cb_mode, mode), (self.cb_bg, bg)):
            cb.blockSignals(True)
            cb.setCurrentIndex(max(0, cb.findData(val)))
            cb.blockSignals(False)
        self.sp_fps.blockSignals(True)
        self.sp_fps.setValue(fps)
        self.sp_fps.blockSignals(False)
        self._compose()
        self._rebuild_order()
        self.i = 0
        self._update_note()
        self._show()
        self.play()

    def _compose(self):
        bg = BACKGROUNDS[self.bg_key()]
        self.qframes = [pil_to_qimage(cutout.flatten(f, bg)) for f in self.frames]

    def _rebuild_order(self):
        self.order = playback.order(len(self.frames), self.mode())
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(0, len(self.order) - 1))
        self.slider.blockSignals(False)
        self.i = min(self.i, max(0, len(self.order) - 1))

    def _mode_changed(self, *_):
        self._rebuild_order()
        self._show()
        if not self.timer.isActive():
            self.play()

    def _bg_changed(self, *_):
        self._compose()
        self._update_note()
        self._show()

    def _update_note(self, *_):
        fmt = self.cb_fmt.currentData()
        if self.has_alpha() and fmt == "mp4":
            self.lbl_note.setText("MP4 has no transparency: frames are flattened onto the chosen background.")
        elif self.has_alpha() and fmt in ("gif", "webm", "png"):
            self.lbl_note.setText("Transparency is kept.")
        else:
            self.lbl_note.setText("")

    # --- playback ------------------------------------------------------------------------------
    def play(self):
        self.timer.start(round(1000 / self.sp_fps.value()))
        self.btn_play.setText("⏸ Pause")

    def pause(self):
        self.timer.stop()
        self.btn_play.setText("▶ Play")

    def toggle(self):
        self.pause() if self.timer.isActive() else self.play()

    def _fps_changed(self, *_):
        if self.timer.isActive():
            self.timer.start(round(1000 / self.sp_fps.value()))

    def _tick(self):
        if self.i + 1 >= len(self.order):
            if playback.repeats(self.mode()):
                self.i = 0
            else:
                self.pause()
                return
        else:
            self.i += 1
        self._show()

    def step(self, d: int):
        self.pause()
        if self.order:
            self.i = (self.i + d) % len(self.order)
            self._show()

    def _slide(self, v: int):
        self.pause()
        self.i = v
        self._show(update_slider=False)

    def _show(self, update_slider: bool = True):
        if not self.order:
            self.screen.set_pixmap(None)
            return
        j = self.order[self.i]
        self.screen.set_pixmap(QPixmap.fromImage(self.qframes[j]))
        self.lbl.setText(f" frame {j + 1} / {len(self.frames)} ")
        if update_slider:
            self.slider.blockSignals(True)
            self.slider.setValue(self.i)
            self.slider.blockSignals(False)

    # --- export ----------------------------------------------------------------------------------
    def playback_frames(self) -> list[Image.Image]:
        """The frames exactly as played (ping-pong included)."""
        return [self.frames[j] for j in self.order]

    def _export(self):
        if not self.frames:
            return
        fmt = self.cb_fmt.currentData()
        fps, loop, frames = self.fps(), playback.repeats(self.mode()), self.playback_frames()
        bg = BACKGROUNDS[self.bg_key()]
        start = self.settings.get("last_out_dir", str(Path.home()))
        if fmt == "png":
            d = QFileDialog.getExistingDirectory(self, "Destination folder", start)
            if not d:
                return
            self.settings["last_out_dir"] = d
            run_task(self, "Writing the images…", lambda pr: ff.write_frames(frames, Path(d), progress=pr),
                     lambda _: open_file(d), cancellable=True)
            return
        ext = ff.FORMATS[fmt][1]
        out, _ = QFileDialog.getSaveFileName(self, "Export the animation",
                                             str(Path(start) / f"animation{ext}"), f"*{ext}")
        if not out:
            return
        if not out.lower().endswith(ext):
            out += ext
        self.settings["last_out_dir"] = str(Path(out).parent)
        run_task(self, "Encoding with FFmpeg…",
                 lambda pr: ff.encode_frames(frames, Path(out), fmt, fps, loop, bg, pr),
                 lambda _: open_file(out))

    def hideEvent(self, e):
        self.pause()
        super().hideEvent(e)


# --------------------------------------------------------------------------- the whole page
class ScanPage(QWidget):
    back = Signal()

    def __init__(self, settings: dict):
        super().__init__()
        self.settings = settings
        self.project: ScanProject | None = None
        self.pages: list[PageRef] = []
        self.key = ""

        self.editor = GridEditor()
        self.preview = AnimPreview()
        self.preview.settings = settings
        self.stack = QStackedWidget()
        self.stack.addWidget(self.editor)
        self.stack.addWidget(self.preview)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

        self.editor.toPreview.connect(self._to_preview)
        self.editor.editFiles.connect(lambda: self.open_dialog(keep=True))
        self.editor.back.connect(self._go_home)
        self.editor.changed.connect(self._autosave_soon)
        self.preview.back.connect(lambda: self.stack.setCurrentWidget(self.editor))
        self._save_timer = QTimer(self, singleShot=True, interval=800)
        self._save_timer.timeout.connect(self.save)

    # --- entry --------------------------------------------------------------------------------
    def start(self):
        self.stack.setCurrentWidget(self.editor)
        self.open_dialog(keep=False)

    def open_dialog(self, keep: bool):
        s = self.settings.setdefault("scan", {})
        defaults = dict(s)
        defaults["last_dir"] = self.settings.get("last_dir", "")
        files = self.project.files if (keep and self.project) else None
        if keep and self.project:
            defaults.update(cols=self.project.cols, rows=self.project.rows, ratio=self.project.ratio)
        dlg = InputDialog(self, defaults, files)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            if not keep or self.project is None:
                self.back.emit()
            return
        self.save()
        self.settings["last_dir"] = dlg.last_dir
        self.load(dlg.files(), dlg.pages, dlg.sp_cols.value(), dlg.sp_rows.value(), dlg.sp_ratio.value())

    def load(self, files, pages, cols, rows, ratio):
        s = self.settings.get("scan", {})
        prj = ScanProject(files=list(files), cols=cols, rows=rows, ratio=ratio,
                          inset=s.get("inset", 0.02), fps=s.get("fps", 12.0),
                          numbers=s.get("numbers", True), font_px=s.get("font_px", 14),
                          hide_numbers=s.get("hide_numbers", False), number_pt=s.get("number_pt", 8.0),
                          bg_remove=s.get("bg_remove", False), crop=s.get("crop", False),
                          playback=s.get("playback", "loop"), view_bg=s.get("view_bg", "checker"))
        self.key = store.project_key(files)
        saved = store.load_project(self.key)
        if saved:
            prj.restore(saved, len(pages))
        self.project, self.pages = prj, pages
        self.editor.set_project(prj, pages)

    # --- saving -------------------------------------------------------------------------------
    def _autosave_soon(self):
        self._save_timer.start()

    def save(self):
        prj = self.project
        if prj is None:
            return
        if self.preview.frames:
            prj.fps, prj.playback, prj.view_bg = self.preview.fps(), self.preview.mode(), self.preview.bg_key()
        store.save_project(self.key, prj.to_dict())
        s = self.settings.setdefault("scan", {})
        s.update({k: getattr(prj, k) for k in ("cols", "rows", "ratio", "inset", "fps", "numbers", "font_px",
                                                "hide_numbers", "number_pt", "bg_remove", "crop",
                                                "playback", "view_bg")})

    def _go_home(self):
        self.save()
        self.back.emit()

    # --- preview ------------------------------------------------------------------------------------
    def _to_preview(self):
        prj = self.project
        self.save()
        params = prj.params()
        pages, grids = list(self.pages), [g.copy() if g else None for g in prj.grids]
        for i, g in enumerate(grids):                 # pages never shown: default grid so nothing is lost
            if g is None:
                w, h = self.editor._display(i)[1]
                grids[i] = extract.default_grid(w, h, params)
        fps, mode, bg = prj.fps, prj.playback, prj.view_bg

        def done(frames):
            self.preview.set_frames(frames, fps, mode, bg)
            self.stack.setCurrentWidget(self.preview)

        run_task(self, "Cutting out the cells…", lambda pr: extract.extract_all(pages, grids, params, pr),
                 done, cancellable=True)

    def cleanup(self):
        self.save()
