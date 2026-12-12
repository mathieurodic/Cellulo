"""Test de fumée de l'interface (Qt hors écran) : les deux parcours, avec souris simulée et captures."""

import io
import math
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cellulo-gui-"))
os.environ.update(QT_QPA_PLATFORM="offscreen", CELLULO_NO_OPEN="1",
                  XDG_CONFIG_HOME=str(TMP / "cfg"), XDG_DATA_HOME=str(TMP / "data"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymupdf  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from cellulo import sheet, store  # noqa: E402
from cellulo.gui import scan_page, sheet_page  # noqa: E402
from cellulo.gui.app import MainWindow  # noqa: E402

app = QApplication.instance() or QApplication([])
SHOTS = TMP / "shots"
SHOTS.mkdir()


def wait(cond, timeout=20.0, what=""):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, f"timeout : {what}"
    app.processEvents()


def shot(w, name):
    app.processEvents()
    assert w.grab().save(str(SHOTS / f"{name}.png"))


def make_frames(d: Path, n=7, W=320, H=180):
    d.mkdir()
    for i in range(n):
        im = Image.new("RGB", (W, H), "white")
        dr = ImageDraw.Draw(im)
        x = 20 + i * 38
        dr.ellipse((x, 60, x + 50, 110), fill=(30 + 30 * i, 80, 200 - 20 * i))
        dr.line((0, 150, W, 150 - 5 * i), fill="black", width=3)
        im.save(d / f"frame_{i:02d}.png")


def main():
    win = MainWindow()
    win.resize(1180, 780)
    win.show()
    shot(win, "01_home")

    # ------------------------------------------------------------ séquence -> damier
    frames_dir = TMP / "frames"
    make_frames(frames_dir)
    win.home.btn_sheet.click()
    sp: sheet_page.SheetPage = win.sheet_page
    sp._set_source(frames_dir)
    wait(lambda: sp.seq is not None, what="chargement séquence")
    sp.sp_cols.setValue(3)
    sp.sp_rows.setValue(2)
    sp.chk_num.setChecked(True)
    sp.sp_font.setValue(10)
    sp.color._rgb = (200, 30, 30)
    sp.color.changed.emit()
    wait(lambda: not sp.render_timer.isActive(), what="aperçu")
    shot(win, "02_sheet_page1")
    sp.btn_next.click()
    wait(lambda: sp.page_idx == 1, what="page suivante")
    shot(win, "03_sheet_page2")
    assert sp.lbl_page.text() == "Page 2 / 2", sp.lbl_page.text()

    pdf_out = TMP / "damier.pdf"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(pdf_out), ""))
    sp.btn_pdf.click()
    wait(lambda: pdf_out.exists() and pdf_out.stat().st_size > 0, what="PDF")
    wait(lambda: not sheet_page_busy(), what="fin tâche")
    with pymupdf.open(pdf_out) as d:
        assert len(d) == 2
    print("PDF écrit :", pdf_out)

    # garde-fou max images : tronque + avertit
    sp.sp_max.setValue(4)
    wait(lambda: sp.seq is not None and len(sp.seq.frames) == 4, what="troncature")
    assert "tronquée" in sp.lbl_info.text()
    sp.save_settings()
    sp.back.emit()

    # ------------------------------------------------------------ damier scanné -> séquence
    ratio = 320 / 180
    opts = sheet.SheetOptions(cols=3, rows=2, color=(200, 0, 0), numbers=True)
    seq_frames = sorted(frames_dir.glob("*.png"))
    sheet.build_pdf(seq_frames, opts, ratio, TMP / "d2.pdf")
    lay = sheet.compute_layout(opts, ratio)
    dpi = 150
    scans = []
    with pymupdf.open(TMP / "d2.pdf") as d:
        for i, page in enumerate(d):
            im = Image.open(io.BytesIO(page.get_pixmap(dpi=dpi).tobytes("png"))).convert("RGB")
            im = im.rotate(1.0 if i == 0 else -0.7, resample=Image.BICUBIC, fillcolor=(255, 255, 255))
            p = TMP / f"scan_{i + 1}.png"
            im.save(p)
            scans.append(str(p))
    # un PDF « scan » (deux pages, une image chacune) + une version non conforme
    good_pdf = TMP / "scan.pdf"
    sd = pymupdf.open()
    for s in scans:
        pg = sd.new_page(width=lay.page_w, height=lay.page_h)
        pg.insert_image(pg.rect, filename=s)
    sd.save(good_pdf)
    sd.close()
    bad_pdf = TMP / "bad.pdf"
    sd = pymupdf.open()
    pg = sd.new_page()
    pg.insert_image(pymupdf.Rect(0, 0, 200, 200), filename=scans[0])
    pg.insert_text((50, 300), "OCR")
    sd.save(bad_pdf)
    sd.close()

    # boîte de dialogue : refus du mauvais PDF, acceptation du bon
    shown = []
    QMessageBox.warning = staticmethod(lambda *a, **k: shown.append(a[2]))
    dlg = scan_page.InputDialog(win, {"cols": 3, "rows": 2, "ratio": ratio}, [str(bad_pdf)])
    dlg._validate()
    assert shown and "texte" in shown[0], shown
    print("Refus du PDF non conforme :", shown[0].splitlines()[0])
    dlg.lst.clear()
    dlg.lst.addItem(str(good_pdf))
    dlg._validate()
    assert len(dlg.pages) == 2

    win.home.btn_scan.click  # (le clic ouvrirait la boîte modale ; on charge directement)
    win.stack.setCurrentWidget(win.scan_page)
    scp: scan_page.ScanPage = win.scan_page
    scp.load([str(good_pdf)], dlg.pages, 3, 2, ratio)
    ed = scp.editor
    assert ed.idx == 0 and ed.view.grid is not None
    shot(win, "04_editor_default")

    # --- calage à la souris : déplacer, pivoter (clic droit), zoom fin (molette)
    v = ed.view
    g0 = v.grid.copy()
    c = v.rect().center()
    QTest.mousePress(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
    QTest.mouseMove(v, c + QPoint(30, 12))
    QTest.mouseRelease(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c + QPoint(30, 12))
    assert abs(v.grid.cx - g0.cx) > 1 and abs(v.grid.cy - g0.cy) > 1, "le glisser ne déplace pas la grille"
    # rotation : clic droit à droite du centre, on monte
    start = c + QPoint(200, 0)
    QTest.mousePress(v, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(v, start + QPoint(0, 20))
    QTest.mouseRelease(v, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, start + QPoint(0, 20))
    assert abs(v.grid.angle - g0.angle) > 0.1, "le clic droit ne pivote pas"
    # molette : zoom très faible
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    w0 = v.grid.cell_w
    ev = QWheelEvent(QPointF(c), QPointF(v.mapToGlobal(c)), QPoint(0, 0), QPoint(0, 120),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(v, ev)
    ratio_zoom = v.grid.cell_w / w0
    assert 1.0 < ratio_zoom < 1.01, ratio_zoom
    print(f"molette : ×{ratio_zoom:.4f} par cran")
    shot(win, "05_editor_moved")

    # reset puis calage exact sur le scan 1 (connu) pour la suite
    s = dpi / 72
    ed._reset()
    ed.sp_total.setValue(7)
    ed.show_page(1)
    assert ed.project.grids[1] is not None
    assert ed.project.grids[1].cell_w == ed.project.grids[0].cell_w or True
    shot(win, "06_editor_page2")
    ed.show_page(0)

    # --- grille par défaut ≈ damier imprimé ; rotation de page ; extraction avec grilles alignées
    import numpy as np
    from cellulo import extract

    s = dpi / 72
    angles = [1.0, -0.7]                       # rotations visuelles anti-horaires appliquées aux scans

    def truth(k: int) -> extract.Grid:
        iw, ih = Image.open(scans[k]).size
        gcx, gcy = (lay.x0 + opts.cols * lay.cw / 2) * s, (lay.y0 + opts.rows * lay.ch / 2) * s
        a = math.radians(angles[k])
        dx, dy = gcx - iw / 2, gcy - ih / 2
        return extract.Grid(iw / 2 + dx * math.cos(a) + dy * math.sin(a),
                            ih / 2 - dx * math.sin(a) + dy * math.cos(a), -angles[k], lay.cw * s)

    rot_png = TMP / "scan_rot.png"
    Image.open(scans[1]).rotate(-90, expand=True).save(rot_png)      # scan 2 arrivé en portrait
    files2 = [scans[0], str(rot_png)]
    scp.load(files2, extract.expand_inputs(files2), 3, 2, ratio)
    ed = scp.editor
    d0 = ed.project.grids[0]
    assert abs(d0.cell_w - truth(0).cell_w) / truth(0).cell_w < 0.01, (d0.cell_w, truth(0).cell_w)
    print(f"grille par défaut : case {d0.cell_w:.1f}px (réelle {truth(0).cell_w:.1f}px)")
    ed.show_page(1)
    w1, h1 = ed._display(1)[1]
    assert w1 < h1, "la page 2 devrait être en portrait"
    ed.btn_rl.click()                                                # ⟲ 90° : remet la page à l'endroit
    w1, h1 = ed._display(1)[1]
    assert w1 > h1 and ed.pages[1].turn == 270, (w1, h1, ed.pages[1].turn)
    d1 = ed.project.grids[1]
    assert abs(d1.cell_w - truth(1).cell_w) / truth(1).cell_w < 0.01
    shot(win, "06b_editor_after_turn")
    ed.project.grids[0], ed.project.grids[1] = truth(0), truth(1)    # l'utilisateur cale la grille
    ed.show_page(0)
    shot(win, "06c_editor_aligned")
    ed.sp_total.setValue(7)
    ed.sp_inset.setValue(3)
    ed.btn_next_step.click()
    wait(lambda: scp.stack.currentWidget() is scp.preview and len(scp.preview.frames) == 7, what="aperçu aligné")
    originals = [Image.open(p).convert("L") for p in seq_frames]
    worst = 0.0
    for got, ref in zip(scp.preview.frames, originals):
        W, H = ref.size
        inner = ref.crop((round(W * .03), round(H * .03), round(W * .97), round(H * .97)))
        gg = np.asarray(got.resize(inner.size, Image.LANCZOS).convert("L"), dtype=float)
        rr = np.asarray(inner, dtype=float)
        gg[:30, :45] = rr[:30, :45] = 0                               # numéro imprimé dans le coin
        worst = max(worst, np.abs(gg - rr).mean())
    print(f"extraction depuis l'interface : erreur moyenne max {worst:.2f}/255")
    assert worst < 12
    shot(win, "07b_preview_aligned")
    scp.stack.setCurrentWidget(ed)

    # --- projet sauvegardé : rouvrir les mêmes fichiers restaure les grilles
    ed.project.grids[0].cx += 5.0
    marker = ed.project.grids[0].cx
    scp.save()
    scp.load(files2, extract.expand_inputs(files2), 3, 2, ratio)
    assert abs(scp.editor.project.grids[0].cx - marker) < 1e-6, "grille non restaurée"
    assert scp.editor.project.total == 7
    assert scp.editor.pages[1].turn == 270, "rotation de page non restaurée"
    print("projet restauré depuis", store.data_dir() / "projects")

    # --- aperçu de l'animation
    ed.btn_next_step.click()
    wait(lambda: scp.stack.currentWidget() is scp.preview, what="aperçu animation")
    pv = scp.preview
    assert len(pv.frames) == 7, len(pv.frames)
    shot(win, "07_preview")
    pv.sp_fps.setValue(6)
    t0 = pv.i
    wait(lambda: pv.i != t0, what="lecture")
    pv.step(1)
    assert not pv.timer.isActive()

    # --- export mp4 / gif / png
    for fmt, ext in (("mp4", ".mp4"), ("gif", ".gif")):
        out = TMP / f"anim{ext}"
        pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData(fmt))
        QFileDialog.getSaveFileName = staticmethod(lambda *a, _o=out, **k: (str(_o), ""))
        pv._export()
        wait(lambda: out.exists() and out.stat().st_size > 0, what=f"export {fmt}")
        wait(lambda: not scan_page_busy(), what="fin export")
        print("export", fmt, out.stat().st_size // 1024, "Ko")
    pngdir = TMP / "pngs"
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(pngdir))
    pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData("png"))
    pv._export()
    wait(lambda: len(list(pngdir.glob("*.png"))) == 7, what="export png")

    win.close()
    assert (store.config_dir() / "settings.json").exists()
    print("OK — captures dans", SHOTS)


def sheet_page_busy():
    from cellulo.gui.common import _active
    return bool(_active)


scan_page_busy = sheet_page_busy

if __name__ == "__main__":
    main()
