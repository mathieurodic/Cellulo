"""Séquence -> damier : choix de la source, réglages, aperçu en direct, export PDF."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from .. import sheet, sources
from .common import open_file, run_task


class PixmapLabel(QLabel):
    """Affiche un pixmap mis à l'échelle de la zone disponible, proportions conservées."""

    def __init__(self):
        super().__init__()
        self._pm: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(QSize(240, 240))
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

    def __init__(self, rgb):
        super().__init__()
        self._rgb = tuple(rgb)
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
        c = QColorDialog.getColor(QColor(*self._rgb), self, "Couleur de la grille")
        if c.isValid():
            self._rgb = (c.red(), c.green(), c.blue())
            self._paint()
            self.changed.emit()


class SheetPage(QWidget):
    back = Signal()

    def __init__(self, settings: dict):
        super().__init__()
        self.settings = settings
        self.opts = sheet.SheetOptions.from_dict(settings.get("sheet"))
        src = settings.get("sheet_source", {})
        self.seq: sources.Sequence | None = None
        self.src_path: Path | None = None
        self.page_idx = 0
        self._loading = False

        # --- panneau de gauche --------------------------------------------------
        self.btn_dir = QPushButton("Dossier d'images…")
        self.btn_file = QPushButton("Archive ou vidéo…")
        self.lbl_src = QLabel("Aucune source choisie")
        self.lbl_src.setWordWrap(True)
        self.sp_fps = QDoubleSpinBox()
        self.sp_fps.setRange(0.1, 120)
        self.sp_fps.setDecimals(2)
        self.sp_fps.setValue(float(src.get("fps", 8)))
        self.sp_fps.setSuffix(" i/s")
        self.sp_fps.setToolTip("Cadence d'extraction (vidéos uniquement)")
        self.sp_max = QSpinBox()
        self.sp_max.setRange(1, 5000)
        self.sp_max.setValue(int(src.get("max_images", 200)))
        self.sp_max.setToolTip("Garde-fou : au-delà, la séquence est tronquée")

        g_src = QGroupBox("Source")
        f = QFormLayout(g_src)
        row = QHBoxLayout()
        row.addWidget(self.btn_dir)
        row.addWidget(self.btn_file)
        f.addRow(row)
        f.addRow(self.lbl_src)
        f.addRow("Extraction vidéo", self.sp_fps)
        f.addRow("Images max.", self.sp_max)

        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 30)
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 30)
        self.color = ColorButton(self.opts.color)
        self.sp_lw = QDoubleSpinBox()
        self.sp_lw.setRange(0.1, 5)
        self.sp_lw.setSingleStep(0.1)
        self.sp_lw.setSuffix(" pt")
        g_grid = QGroupBox("Grille")
        f = QFormLayout(g_grid)
        row = QHBoxLayout()
        row.addWidget(self.sp_cols)
        row.addWidget(QLabel("×"))
        row.addWidget(self.sp_rows)
        f.addRow("Colonnes × lignes", row)
        f.addRow("Couleur", self.color)
        f.addRow("Épaisseur", self.sp_lw)

        self.chk_num = QCheckBox("Numéroter les cases")
        self.sp_font = QDoubleSpinBox()
        self.sp_font.setRange(3, 40)
        self.sp_font.setSuffix(" pt")
        self.sp_font.setToolTip("Police à chasse fixe, coin supérieur gauche de la case")
        g_num = QGroupBox("Numéros")
        f = QFormLayout(g_num)
        f.addRow(self.chk_num)
        f.addRow("Taille de police", self.sp_font)

        self.cb_paper = QComboBox()
        self.cb_paper.addItems(list(sheet.PAPERS_MM))
        self.cb_orient = QComboBox()
        for label, val in (("Automatique", "auto"), ("Portrait", "portrait"), ("Paysage", "landscape")):
            self.cb_orient.addItem(label, val)
        self.sp_margin = QDoubleSpinBox()
        self.sp_margin.setRange(0, 50)
        self.sp_margin.setSuffix(" mm")
        self.chk_footer = QCheckBox("Réglages en pied de page")
        self.chk_footer.setToolTip("Inscrit « colonnes×lignes, ratio » sous la grille : utile pour le rescan")
        g_page = QGroupBox("Page")
        f = QFormLayout(g_page)
        f.addRow("Format", self.cb_paper)
        f.addRow("Orientation", self.cb_orient)
        f.addRow("Marges", self.sp_margin)
        f.addRow(self.chk_footer)

        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        self.btn_pdf = QPushButton("Générer le PDF…")
        self.btn_pdf.setDefault(True)
        self.btn_back = QPushButton("← Accueil")

        left = QVBoxLayout()
        for w in (g_src, g_grid, g_num, g_page):
            left.addWidget(w)
        left.addWidget(self.lbl_info)
        left.addStretch(1)
        left.addWidget(self.btn_pdf)
        left.addWidget(self.btn_back)
        left_w = QWidget()
        left_w.setLayout(left)
        left_w.setFixedWidth(300)

        # --- aperçu ----------------------------------------------------------------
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

        # --- signaux -----------------------------------------------------------------
        self.render_timer = QTimer(self, singleShot=True, interval=120)
        self.render_timer.timeout.connect(self._render)
        self.reload_timer = QTimer(self, singleShot=True, interval=700)
        self.reload_timer.timeout.connect(self._reload)

        for w in (self.sp_cols, self.sp_rows, self.sp_lw, self.sp_font, self.sp_margin):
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
        self.btn_back.clicked.connect(self.back.emit)
        self._update_info()

    # --- réglages ---------------------------------------------------------------------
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
        self.settings["sheet"] = self.opts.to_dict()
        self.settings["sheet_source"] = {"fps": self.sp_fps.value(), "max_images": self.sp_max.value()}

    # --- source ------------------------------------------------------------------------
    def _choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Dossier d'images", self.settings.get("last_dir", ""))
        if d:
            self._set_source(Path(d))

    def _choose_file(self):
        f, _ = QFileDialog.getOpenFileName(
            self, "Archive ou vidéo", self.settings.get("last_dir", ""),
            "Archives et vidéos (*.zip *.cbz *.tar *.tar.gz *.tgz *.tar.bz2 *.tar.xz "
            "*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.gif *.mpg *.mpeg);;Tous les fichiers (*)")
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
            self.lbl_src.setText(f"{seq.description}\n{len(seq.frames)} image(s), "
                                 f"ratio {seq.ratio:.3f}")
            self._update_info()
            self._render()

        w = run_task(self, "Chargement de la séquence…",
                     lambda progress: sources.load_sequence(path, fps, mx, progress), done)
        w.failed.connect(lambda msg: setattr(self, "_loading", False))

    def _update_info(self):
        if not self.seq:
            self.lbl_info.setText("Choisissez un dossier, une archive ou une vidéo.")
            self.btn_pdf.setEnabled(False)
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            self.lbl_page.setText("")
            return
        o, n = self.opts, len(self.seq.frames)
        pages = sheet.pages_needed(n, o)
        text = f"{n} image(s) → {pages} page(s) de {o.cols}×{o.rows}."
        try:
            lay = sheet.compute_layout(o, self.seq.ratio)
            text += f"\nCase : {lay.cw / sheet.MM:.0f} × {lay.ch / sheet.MM:.0f} mm ({lay.orientation})."
        except ValueError as e:
            text += f"\n{e}"
        if self.seq.truncated:
            text += (f"\n⚠ Séquence tronquée à {n} images (limite « Images max. »). "
                     "Augmentez-la ou baissez les i/s d'extraction.")
        self.lbl_info.setText(text)
        self.btn_pdf.setEnabled(True)
        self.page_idx = min(self.page_idx, max(0, pages - 1))
        self.lbl_page.setText(f"Page {self.page_idx + 1} / {pages}")
        self.btn_prev.setEnabled(self.page_idx > 0)
        self.btn_next.setEnabled(self.page_idx < pages - 1)

    def _goto(self, idx: int):
        self.page_idx = idx
        self._update_info()
        self._render()

    def _render(self):
        if not self.seq:
            self.preview.set_pixmap(None)
            return
        try:
            png = sheet.render_page_png(self.seq.frames, self.opts, self.seq.ratio, self.page_idx)
        except ValueError as e:
            self.preview.set_pixmap(None)
            self.preview.setText(str(e))
            return
        pm = QPixmap()
        pm.loadFromData(png)
        self.preview.set_pixmap(pm)

    # --- export ------------------------------------------------------------------------
    def _generate(self):
        if not self.seq:
            return
        default = str(Path(self.settings.get("last_out_dir", Path.home()))
                      / f"{self.src_path.stem}-damier.pdf")
        out, _ = QFileDialog.getSaveFileName(self, "Enregistrer le damier", default, "PDF (*.pdf)")
        if not out:
            return
        if not out.lower().endswith(".pdf"):
            out += ".pdf"
        self.settings["last_out_dir"] = str(Path(out).parent)
        frames, opts, ratio = list(self.seq.frames), sheet.SheetOptions.from_dict(self.opts.to_dict()), self.seq.ratio

        def done(n_pages):
            open_file(out)

        run_task(self, "Génération du PDF…", lambda progress: sheet.build_pdf(
            frames, opts, ratio, Path(out), progress), done, cancellable=True)

    def cleanup(self):
        if self.seq:
            self.seq.cleanup()
            self.seq = None
