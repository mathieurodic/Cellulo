"""Damier scanné -> animation : fichiers, calage de la grille page par page, aperçu et export."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QListWidget, QMessageBox, QPushButton, QSlider,
                               QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from .. import extract, store
from .. import ffmpeg as ff
from ..extract import Grid, PageRef, Params
from ..sources import natural_key
from .common import open_file, pil_to_qimage, run_task
from .sheet_page import PixmapLabel

DISPLAY_MAX = 3000  # taille max (px) de l'image affichée dans l'éditeur


# --------------------------------------------------------------------------- modèle
@dataclass
class ScanProject:
    files: list[str]
    cols: int = 3
    rows: int = 2
    ratio: float = 16 / 9
    inset: float = 0.02
    total: int = 0
    fps: float = 12.0
    numbers: bool = True
    font_px: int = 14
    grids: list = field(default_factory=list)  # list[Grid | None]
    turns: list = field(default_factory=list)  # quarts de tour par page (0/90/180/270)

    def params(self) -> Params:
        return Params(self.cols, self.rows, self.ratio, self.inset, self.total)

    def to_dict(self) -> dict:
        return {
            "files": self.files, "cols": self.cols, "rows": self.rows, "ratio": self.ratio,
            "inset": self.inset, "total": self.total, "fps": self.fps, "numbers": self.numbers,
            "font_px": self.font_px, "grids": [g.to_dict() if g else None for g in self.grids],
            "turns": self.turns,
        }

    def restore(self, d: dict, n_pages: int) -> None:
        """Reprend les réglages d'un projet enregistré (si la géométrie correspond)."""
        if (d.get("cols"), d.get("rows")) != (self.cols, self.rows) \
                or abs(float(d.get("ratio", 0)) - self.ratio) > 1e-6:
            return
        for k in ("inset", "fps", "numbers", "font_px"):
            if k in d:
                setattr(self, k, d[k])
        self.total = int(d.get("total", 0))
        saved = d.get("grids", [])
        turns = d.get("turns", [])
        if len(saved) == n_pages:
            try:
                self.grids = [Grid.from_dict(g) if g else None for g in saved]
                if len(turns) == n_pages:
                    self.turns = [int(t) % 360 for t in turns]
            except (KeyError, TypeError, ValueError):
                self.grids = []


# --------------------------------------------------------------------------- 1. boîte de dialogue d'entrée
class InputDialog(QDialog):
    FILTER = "Scans (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp);;Tous les fichiers (*)"

    def __init__(self, parent, defaults: dict, files: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Damier scanné → animation")
        self.setMinimumWidth(520)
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
        self.sp_ratio.setToolTip("Largeur / hauteur d'une case. Il est inscrit en pied de page des damiers "
                                 "générés par Cellulo (ex. 16:9 = 1.778).")

        self.lst = QListWidget()
        self.lst.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for f in files or []:
            self.lst.addItem(f)
        b_add, b_del = QPushButton("Ajouter…"), QPushButton("Retirer")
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
        form.addRow("Damier (colonnes × lignes)", dims)
        form.addRow("Format d'une case (L/H)", self.sp_ratio)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._validate)
        self.buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("Scans (PDF d'une image par page, ou images), dans l'ordre des pages :"))
        lay.addLayout(files_row, 1)
        lay.addWidget(self.buttons)

    def files(self) -> list[str]:
        return [self.lst.item(i).text() for i in range(self.lst.count())]

    def _add(self):
        names, _ = QFileDialog.getOpenFileNames(self, "Ajouter des scans", self.last_dir, self.FILTER)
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
            QMessageBox.warning(self, "Cellulo", "Ajoutez au moins un fichier.")
            return
        try:
            self.pages = extract.expand_inputs(files)
        except extract.ScanInputError as e:
            QMessageBox.warning(self, "Fichiers refusés", "\n".join(e.problems[:12]))
            return
        self.accept()


# --------------------------------------------------------------------------- 2. éditeur de grille
class GridView(QWidget):
    """Page scannée en noir et blanc + grille rouge.

    glisser = déplacer · clic droit + glisser = pivoter · molette = zoom fin (Maj = plus rapide)
    Ctrl+molette = zoom de la vue · clic milieu = déplacer la vue · flèches = ajustement au pixel
    """

    gridChanged = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(False)
        self.image: QImage | None = None
        self.size_px = (1, 1)
        self.grid: Grid | None = None
        self.params = Params(3, 2, 16 / 9)
        self.first_index = 0
        self.total = 0
        self.show_numbers = True
        self.font_px = 14
        self.z = 1.0
        self.pan = QPointF(0, 0)
        self._mode: str | None = None
        self._last = QPointF()
        self._ang = 0.0

    # --- état -------------------------------------------------------------------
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

    # --- dessin -----------------------------------------------------------------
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

        # cases hors séquence (au-delà du nombre total d'images) : teintées
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 0, 0, 50))
        for k in range(prm.cols * prm.rows):
            if self.first_index + k >= self.total:
                p.drawRect(QRectF(x0 + (k % prm.cols) * cw, y0 + (k // prm.cols) * ch, cw, ch))

        # marge intérieure rognée (pointillés orangés)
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

        # grille rouge
        pen = QPen(QColor(255, 20, 20))
        pen.setCosmetic(True)
        pen.setWidthF(1.6)
        p.setPen(pen)
        for i in range(prm.cols + 1):
            p.drawLine(QPointF(x0 + i * cw, y0), QPointF(x0 + i * cw, y0 + prm.rows * ch))
        for j in range(prm.rows + 1):
            p.drawLine(QPointF(x0, y0 + j * ch), QPointF(x0 + prm.cols * cw, y0 + j * ch))

        # numéros (même ordre que l'extraction), police à chasse fixe, coin haut-gauche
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

    # --- interaction --------------------------------------------------------------
    def mousePressEvent(self, e):
        if self.grid is None:
            return
        self.setFocus()
        b = e.button()
        self._last = e.position()
        if b == Qt.MouseButton.LeftButton:
            self._mode = "move"
        elif b == Qt.MouseButton.RightButton:
            self._mode = "rot"
            q = self._to_img(e.position())
            self._ang = math.atan2(q.y() - self.grid.cy, q.x() - self.grid.cx)
        elif b == Qt.MouseButton.MiddleButton:
            self._mode = "pan"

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
        if mods & Qt.KeyboardModifier.ControlModifier:      # zoom de la vue, autour du curseur
            f = 1.15 ** notches
            old = self._to_img(e.position())
            self.z *= f
            self.pan = e.position() - QPointF(old.x() * self.z, old.y() * self.z)
            self.update()
        elif self.grid is not None:                          # zoom de la grille, très fin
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
        if ctrl and dx:                       # Ctrl+←/→ : rotation fine
            g.angle += dx * (0.5 if big else 0.05)
        elif ctrl and dy:                     # Ctrl+↑/↓ : zoom fin
            self._zoom_grid(1.0 + (-dy) * (0.01 if big else 0.001))
            return
        else:                                 # flèches : 1 px (Maj : 10 px)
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

        self.view = GridView()
        self.view.gridChanged.connect(self.changed)
        self.btn_prev, self.btn_next = QPushButton("◀"), QPushButton("▶")
        self.lbl_page = QLabel("")
        self.btn_copy = QPushButton("Copier la grille de la page précédente")
        self.btn_reset = QPushButton("Réinitialiser")
        self.btn_fit = QPushButton("Ajuster la vue")
        self.btn_rl = QPushButton("⟲ 90°")
        self.btn_rr = QPushButton("⟳ 90°")
        for b in (self.btn_rl, self.btn_rr):
            b.setToolTip("Tourner la page scannée d'un quart de tour (damier scanné de travers)")

        self.sp_total = QSpinBox()
        self.sp_total.setToolTip("Nombre d'images utiles : les cases suivantes sont ignorées (teintées).")
        self.sp_inset = QDoubleSpinBox()
        self.sp_inset.setRange(0, 25)
        self.sp_inset.setSingleStep(0.5)
        self.sp_inset.setSuffix(" %")
        self.sp_inset.setToolTip("Marge rognée à l'intérieur de chaque case (pour exclure les traits de la grille).")
        self.sp_ratio = QDoubleSpinBox()
        self.sp_ratio.setRange(0.1, 10)
        self.sp_ratio.setDecimals(3)
        self.sp_ratio.setSingleStep(0.01)
        self.chk_num = QCheckBox("Numéros")
        self.sp_font = QSpinBox()
        self.sp_font.setRange(6, 60)
        self.sp_font.setSuffix(" px")

        self.btn_files = QPushButton("Fichiers…")
        self.btn_home = QPushButton("← Accueil")
        self.btn_next_step = QPushButton("Aperçu de l'animation →")
        self.btn_next_step.setDefault(True)

        top = QHBoxLayout()
        for w in (self.btn_prev, self.lbl_page, self.btn_next, self.btn_rl, self.btn_rr,
                  self.btn_copy, self.btn_reset, self.btn_fit):
            top.addWidget(w)
        top.addStretch(1)
        mid = QHBoxLayout()
        for text, w in (("Images au total", self.sp_total), ("Marge intérieure", self.sp_inset),
                        ("Format case L/H", self.sp_ratio)):
            mid.addWidget(QLabel(text))
            mid.addWidget(w)
        mid.addWidget(self.chk_num)
        mid.addWidget(self.sp_font)
        mid.addStretch(1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.btn_home)
        bottom.addWidget(self.btn_files)
        hint = QLabel("Glisser : déplacer · Clic droit + glisser : pivoter · Molette : zoom fin (Maj : rapide) · "
                      "Ctrl+molette : zoom de la vue · Clic milieu : déplacer la vue · Flèches : 1 px")
        hint.setStyleSheet("color:#888;")
        hint.setWordWrap(True)
        bottom.addWidget(hint, 1)
        bottom.addWidget(self.btn_next_step)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(mid)
        lay.addWidget(self.view, 1)
        lay.addLayout(bottom)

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
        self.sp_total.valueChanged.connect(self._params_changed)
        self.sp_inset.valueChanged.connect(self._params_changed)
        self.sp_ratio.valueChanged.connect(self._ratio_changed)
        self.chk_num.toggled.connect(self._params_changed)
        self.sp_font.valueChanged.connect(self._params_changed)

    # --- chargement -----------------------------------------------------------------
    def set_project(self, project: ScanProject, pages: list[PageRef]):
        self.project, self.pages, self._cache = project, pages, {}
        n = len(pages)
        if len(project.grids) != n:
            project.grids = [None] * n
        if len(project.turns) != n:
            project.turns = [0] * n
        for ref, t in zip(pages, project.turns):
            ref.turn = t
        cap = n * project.cols * project.rows
        project.total = cap if project.total <= 0 else min(project.total, cap)
        for w in (self.sp_total, self.sp_inset, self.sp_ratio, self.chk_num, self.sp_font):
            w.blockSignals(True)
        self.sp_total.setRange(1, cap)
        self.sp_total.setValue(project.total)
        self.sp_inset.setValue(project.inset * 100)
        self.sp_ratio.setValue(project.ratio)
        self.chk_num.setChecked(project.numbers)
        self.sp_font.setValue(project.font_px)
        for w in (self.sp_total, self.sp_inset, self.sp_ratio, self.chk_num, self.sp_font):
            w.blockSignals(False)
        self.sp_font.setEnabled(project.numbers)
        self.show_page(0)

    def _display(self, i: int):
        if i not in self._cache:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                im = self.pages[i].load()
                size = im.size
                g = im.convert("L")
                im.close()
                f = min(1.0, DISPLAY_MAX / max(size))
                if f < 1:
                    g = g.resize((max(1, round(size[0] * f)), max(1, round(size[1] * f))), Image.BILINEAR)
                qi = QImage(g.tobytes(), g.width, g.height, g.width, QImage.Format.Format_Grayscale8).copy()
                self._cache[i] = (qi, size)
            finally:
                QApplication.restoreOverrideCursor()
        return self._cache[i]

    def show_page(self, i: int, fresh: bool = False):
        if not self.pages or not 0 <= i < len(self.pages):
            return
        prj = self.project
        self.idx = i
        qi, size = self._display(i)
        if prj.grids[i] is None:          # nouvelle page : on part de la grille précédente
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

    def _pages_same_size(self, a: int, b: int, size_b) -> bool:
        ca = self._cache.get(a)
        return ca is not None and ca[1] == size_b

    # --- actions -----------------------------------------------------------------------
    def _copy_prev(self):
        prj, i = self.project, self.idx
        if i > 0 and prj.grids[i - 1] is not None:
            prj.grids[i] = prj.grids[i - 1].copy()
            self.view.grid = prj.grids[i]
            self.view.update()
            self.changed.emit()

    def _turn(self, delta: int):
        """Tourne la page courante d'un quart de tour ; sa grille repart de la grille par défaut."""
        prj, i = self.project, self.idx
        ref = self.pages[i]
        ref.turn = (ref.turn + delta) % 360
        prj.turns[i] = ref.turn
        prj.grids[i] = None
        self._cache.pop(i, None)
        self.show_page(i, fresh=True)

    def _reset(self):
        prj, i = self.project, self.idx
        size = self._display(i)[1]
        prj.grids[i] = extract.default_grid(size[0], size[1], prj.params())
        self.view.grid = prj.grids[i]
        self.view.update()
        self.changed.emit()

    def _params_changed(self, *_):
        prj = self.project
        if prj is None:
            return
        prj.total = self.sp_total.value()
        prj.inset = self.sp_inset.value() / 100
        prj.numbers = self.chk_num.isChecked()
        prj.font_px = self.sp_font.value()
        self.sp_font.setEnabled(prj.numbers)
        v = self.view
        v.params, v.total, v.show_numbers, v.font_px = prj.params(), prj.total, prj.numbers, prj.font_px
        v.update()
        self.changed.emit()

    def _ratio_changed(self, *_):
        prj = self.project
        if prj is None:
            return
        prj.ratio = self.sp_ratio.value()   # la largeur de case est conservée, seule la hauteur change
        self.view.params = prj.params()
        self.view.update()
        self.changed.emit()


# --------------------------------------------------------------------------- 3. aperçu de l'animation
class AnimPreview(QWidget):
    back = Signal()

    def __init__(self):
        super().__init__()
        self.frames: list[Image.Image] = []
        self.qframes: list[QImage] = []
        self.i = 0
        self.settings: dict = {}

        self.screen = PixmapLabel()
        self.btn_play = QPushButton("⏸ Pause")
        self.btn_prev, self.btn_next = QPushButton("◀ Image"), QPushButton("Image ▶")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.lbl = QLabel("")
        self.sp_fps = QDoubleSpinBox()
        self.sp_fps.setRange(0.5, 60)
        self.sp_fps.setDecimals(1)
        self.sp_fps.setSuffix(" i/s")
        self.chk_loop = QCheckBox("Boucle")
        self.chk_loop.setChecked(True)
        self.cb_fmt = QComboBox()
        for key, (label, _) in ff.FORMATS.items():
            self.cb_fmt.addItem(label, key)
        self.btn_export = QPushButton("Exporter…")
        self.btn_back = QPushButton("← Retour au calage")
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
        row2.addWidget(QLabel("Cadence"))
        row2.addWidget(self.sp_fps)
        row2.addWidget(self.chk_loop)
        row2.addSpacing(20)
        row2.addWidget(self.cb_fmt)
        row2.addWidget(self.btn_export)
        lay = QVBoxLayout(self)
        lay.addWidget(self.screen, 1)
        lay.addLayout(row1)
        lay.addLayout(row2)

        self.btn_play.clicked.connect(self.toggle)
        self.btn_prev.clicked.connect(lambda: self.step(-1))
        self.btn_next.clicked.connect(lambda: self.step(1))
        self.slider.valueChanged.connect(self._slide)
        self.sp_fps.valueChanged.connect(self._fps_changed)
        self.btn_export.clicked.connect(self._export)
        self.btn_back.clicked.connect(self.back.emit)

    def set_frames(self, frames: list[Image.Image], fps: float):
        self.frames = frames
        self.qframes = [pil_to_qimage(f) for f in frames]
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(0, len(frames) - 1))
        self.slider.blockSignals(False)
        self.sp_fps.blockSignals(True)
        self.sp_fps.setValue(fps)
        self.sp_fps.blockSignals(False)
        self.i = 0
        self._show()
        self.play()

    def fps(self) -> float:
        return self.sp_fps.value()

    # --- lecture --------------------------------------------------------------------
    def play(self):
        self.timer.start(round(1000 / self.sp_fps.value()))
        self.btn_play.setText("⏸ Pause")

    def pause(self):
        self.timer.stop()
        self.btn_play.setText("▶ Lecture")

    def toggle(self):
        self.pause() if self.timer.isActive() else self.play()

    def _fps_changed(self, *_):
        if self.timer.isActive():
            self.timer.start(round(1000 / self.sp_fps.value()))

    def _tick(self):
        if self.i + 1 >= len(self.qframes):
            if self.chk_loop.isChecked():
                self.i = 0
            else:
                self.pause()
                return
        else:
            self.i += 1
        self._show()

    def step(self, d: int):
        self.pause()
        if self.qframes:
            self.i = (self.i + d) % len(self.qframes)
            self._show()

    def _slide(self, v: int):
        self.pause()
        self.i = v
        self._show(update_slider=False)

    def _show(self, update_slider: bool = True):
        if not self.qframes:
            self.screen.set_pixmap(None)
            return
        self.screen.set_pixmap(QPixmap.fromImage(self.qframes[self.i]))
        self.lbl.setText(f" {self.i + 1} / {len(self.qframes)} ")
        if update_slider:
            self.slider.blockSignals(True)
            self.slider.setValue(self.i)
            self.slider.blockSignals(False)

    # --- export --------------------------------------------------------------------------
    def _export(self):
        if not self.frames:
            return
        fmt = self.cb_fmt.currentData()
        fps, loop, frames = self.fps(), self.chk_loop.isChecked(), self.frames
        start = self.settings.get("last_out_dir", str(Path.home()))
        if fmt == "png":
            d = QFileDialog.getExistingDirectory(self, "Dossier de destination", start)
            if not d:
                return
            self.settings["last_out_dir"] = d
            run_task(self, "Écriture des images…", lambda pr: ff.write_frames(frames, Path(d), progress=pr),
                     lambda _: open_file(d), cancellable=True)
            return
        ext = ff.FORMATS[fmt][1]
        out, _ = QFileDialog.getSaveFileName(self, "Exporter l'animation",
                                             str(Path(start) / f"animation{ext}"), f"*{ext}")
        if not out:
            return
        if not out.lower().endswith(ext):
            out += ext
        self.settings["last_out_dir"] = str(Path(out).parent)
        run_task(self, "Encodage avec FFmpeg…",
                 lambda pr: ff.encode_frames(frames, Path(out), fmt, fps, loop, pr),
                 lambda _: open_file(out))

    def hideEvent(self, e):
        self.pause()
        super().hideEvent(e)


# --------------------------------------------------------------------------- page complète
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

    # --- entrée ----------------------------------------------------------------------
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
                          numbers=s.get("numbers", True), font_px=s.get("font_px", 14))
        self.key = store.project_key(files)
        saved = store.load_project(self.key)
        if saved:
            prj.restore(saved, len(pages))
        self.project, self.pages = prj, pages
        self.editor.set_project(prj, pages)

    # --- sauvegarde ---------------------------------------------------------------------
    def _autosave_soon(self):
        self._save_timer.start()

    def save(self):
        prj = self.project
        if prj is None:
            return
        if self.preview.frames:
            prj.fps = self.preview.fps()
        store.save_project(self.key, prj.to_dict())
        s = self.settings.setdefault("scan", {})
        s.update(cols=prj.cols, rows=prj.rows, ratio=prj.ratio, inset=prj.inset,
                 fps=prj.fps, numbers=prj.numbers, font_px=prj.font_px)

    def _go_home(self):
        self.save()
        self.back.emit()

    # --- aperçu ------------------------------------------------------------------------------
    def _to_preview(self):
        prj = self.project
        self.save()
        params = prj.params()
        pages, grids = list(self.pages), [g.copy() for g in prj.grids]
        if any(g is None for g in grids):
            # pages jamais affichées : grille par défaut pour ne rien perdre
            for i, g in enumerate(grids):
                if g is None:
                    w, h = self.editor._display(i)[1]
                    grids[i] = extract.default_grid(w, h, params)
        fps = prj.fps

        def done(frames):
            self.preview.set_frames(frames, fps)
            self.stack.setCurrentWidget(self.preview)

        run_task(self, "Découpe des cases…", lambda pr: extract.extract_all(pages, grids, params, pr),
                 done, cancellable=True)

    def cleanup(self):
        self.save()
