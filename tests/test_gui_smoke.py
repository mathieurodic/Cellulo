"""GUI smoke test (offscreen Qt): all three flows, simulated mouse, 0.2.0 features, screenshots."""

import io
import math
import os
import re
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
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtPrintSupport import QPrinter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QGroupBox, QLabel,  # noqa: E402
                               QMessageBox, QPushButton, QRadioButton)

from cellulo import extract, playback, sheet, store  # noqa: E402
from cellulo.gui import common, scan_page  # noqa: E402
from cellulo.gui.app import MainWindow  # noqa: E402

app = QApplication.instance() or QApplication([])
SHOTS = TMP / "shots"
SHOTS.mkdir()


def busy():
    return bool(common._active)


def wait(cond, timeout=30.0, what=""):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, f"timeout: {what}"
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


def check_english(win):
    """No French left in any visible text."""
    french = re.compile(r"[éèêàçùôîû]|\b(Choisir|Dossier|Aperçu|Générer|Imprimer|Retour|Accueil|Fichiers|Quitter)\b")
    texts = []
    for cls in (QPushButton, QLabel, QCheckBox, QRadioButton, QGroupBox):
        for w in win.findChildren(cls):
            t = w.title() if isinstance(w, QGroupBox) else w.text()
            texts.append(t)
    for cb in win.findChildren(QComboBox):
        texts += [cb.itemText(i) for i in range(cb.count())]
    bad = [t for t in texts if french.search(t)]
    assert not bad, f"French text left: {bad}"


def main():
    win = MainWindow()
    win.resize(1260, 820)
    win.show()
    shot(win, "01_home")
    assert "Blank sheet" in win.home.btn_blank.text()
    check_english(win)

    # ------------------------------------------------------------ sequence -> sheet (+ print)
    frames_dir = TMP / "frames"
    make_frames(frames_dir)
    win.home.btn_sheet.click()
    sp = win.sheet_page
    sp._set_source(frames_dir)
    wait(lambda: sp.seq is not None, what="sequence loading")
    sp.sp_cols.setValue(3)
    sp.sp_rows.setValue(2)
    sp.chk_num.setChecked(True)
    sp.sp_font.setValue(10)
    sp.color.set_rgb((200, 30, 30))
    sp.color.changed.emit()
    wait(lambda: not sp.render_timer.isActive(), what="preview")
    assert "5 unused cell(s)" in sp.lbl_info.text(), sp.lbl_info.text()
    shot(win, "02_sheet_page1")
    sp.btn_next.click()
    wait(lambda: sp.page_idx == 1, what="next page")
    shot(win, "03_sheet_page2_crosses")
    assert sp.lbl_page.text() == "Page 2 / 2", sp.lbl_page.text()

    pdf_out = TMP / "sheet.pdf"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(pdf_out), ""))
    sp.btn_pdf.click()
    wait(lambda: pdf_out.exists() and pdf_out.stat().st_size > 0 and not busy(), what="PDF")
    with pymupdf.open(pdf_out) as d:
        assert len(d) == 2
        pdf_size = (d[0].rect.width, d[0].rect.height)
    print("PDF written:", pdf_out)

    # Print: a temporary PDF is generated, then printed (here: to a PDF "printer"), then deleted.
    printed, seen = TMP / "printed.pdf", {}

    def fake_print(parent, path):
        seen["tmp"] = path
        seen["existed"] = os.path.exists(path)
        pr = QPrinter(QPrinter.PrinterMode.HighResolution)
        pr.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        pr.setOutputFileName(str(printed))
        common.render_pdf_to_printer(path, pr)
        return True

    sp.print_fn = fake_print
    sp.btn_print.click()
    wait(lambda: printed.exists() and not busy() and "tmp" in seen, what="printing")
    wait(lambda: not os.path.exists(seen["tmp"]), what="temp PDF removal")
    assert seen["existed"] and "cellulo-print-" in seen["tmp"]
    with pymupdf.open(printed) as d:
        assert len(d) == 2, len(d)
        w, h = d[0].rect.width, d[0].rect.height
        assert abs(max(w, h) - max(pdf_size)) < 2 and abs(min(w, h) - min(pdf_size)) < 2, ((w, h), pdf_size)
        assert (w > h) == (pdf_size[0] > pdf_size[1]), "orientation lost when printing"
    print("print: temporary PDF printed 1:1 and removed")

    sp.sp_max.setValue(4)                               # safety net truncates + warns
    wait(lambda: sp.seq is not None and len(sp.seq.frames) == 4, what="truncation")
    assert "truncated" in sp.lbl_info.text()
    sp.save_settings()
    sp.back.emit()

    # ------------------------------------------------------------ blank sheet
    win.home.btn_blank.click()
    bp = win.blank_page
    assert win.stack.currentWidget() is bp
    bp.sp_cols.setValue(4)
    bp.sp_rows.setValue(2)
    bp.sp_count.setValue(10)
    bp.sp_ratio.setValue(1.5)
    wait(lambda: not bp.render_timer.isActive(), what="blank preview")
    assert "6 unused cell(s)" in bp.lbl_info.text(), bp.lbl_info.text()
    bp.btn_next.click()
    wait(lambda: bp.page_idx == 1, what="blank page 2")
    shot(win, "04_blank_sheet_page2")
    blank_out = TMP / "blank.pdf"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(blank_out), ""))
    bp.btn_pdf.click()
    wait(lambda: blank_out.exists() and blank_out.stat().st_size > 0 and not busy(), what="blank PDF")
    with pymupdf.open(blank_out) as d:
        assert len(d) == 2
        assert "ratio 1.500" in d[0].get_text()
        assert "1" in d[0].get_text() and "10" in d[1].get_text()
    bp.save_settings()
    bp.back.emit()
    print("blank sheet: 10 numbered empty cells over 2 pages")

    # ------------------------------------------------------------ scanned sheet -> sequence
    ratio = 320 / 180
    opts = sheet.SheetOptions(cols=3, rows=2, color=(200, 0, 0), numbers=True)
    seq_frames = sorted(frames_dir.glob("*.png"))
    sheet.build_pdf(seq_frames, opts, ratio, TMP / "d2.pdf")
    lay = sheet.compute_layout(opts, ratio)
    dpi = 150
    s = dpi / 72
    angles = [1.0, -0.7]
    scans = []
    with pymupdf.open(TMP / "d2.pdf") as d:
        for i, page in enumerate(d):
            im = Image.open(io.BytesIO(page.get_pixmap(dpi=dpi).tobytes("png"))).convert("RGB")
            im = im.rotate(angles[i], resample=Image.BICUBIC, fillcolor=(255, 255, 255))
            p = TMP / f"scan_{i + 1}.png"
            im.save(p)
            scans.append(str(p))
    good_pdf = TMP / "scan.pdf"
    sd = pymupdf.open()
    for sc in scans:
        pg = sd.new_page(width=lay.page_w, height=lay.page_h)
        pg.insert_image(pg.rect, filename=sc)
    sd.save(good_pdf)
    sd.close()

    # dialog: a non-scan PDF can be rasterized on request, or refused
    asked = []
    QMessageBox.warning = staticmethod(lambda *a, **k: asked.append(("warning", a[2])))
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(("question", a[2])),
                                                         QMessageBox.StandardButton.No)[1])
    dlg = scan_page.InputDialog(win, {"cols": 3, "rows": 2, "ratio": ratio}, [str(TMP / "d2.pdf")])
    dlg._validate()
    assert asked and asked[0][0] == "question" and "Rasterize" in asked[0][1], asked
    assert not dlg.pages and dlg.result() != dlg.DialogCode.Accepted
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    dlg._validate()
    assert len(dlg.pages) == 2 and all(p.raster_dpi == 300 for p in dlg.pages)
    print("dialog: non-scan PDF rasterized after confirmation")
    dlg.lst.clear()
    dlg.lst.addItem(str(good_pdf))
    dlg._validate()
    assert len(dlg.pages) == 2 and all(p.raster_dpi == 0 for p in dlg.pages)

    win.stack.setCurrentWidget(win.scan_page)
    scp = win.scan_page
    scp.load([str(good_pdf)], dlg.pages, 3, 2, ratio)
    ed = scp.editor
    v = ed.view
    assert ed.idx == 0 and v.grid is not None
    shot(win, "05_editor_default")

    # --- tools: Position / Rotation / Zoom radio buttons, dragging with the LEFT button only
    c = v.rect().center()

    def left_drag(a, b):
        QTest.mousePress(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
        QTest.mouseMove(v, b)
        QTest.mouseRelease(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)

    g0 = v.grid.copy()
    ed.rb_move.setChecked(True)
    left_drag(c, c + QPoint(30, 12))
    assert abs(v.grid.cx - g0.cx) > 1 and abs(v.grid.cy - g0.cy) > 1, "Position tool does not move the grid"
    assert abs(v.grid.angle - g0.angle) < 1e-9 and abs(v.grid.cell_w - g0.cell_w) < 1e-9

    g1 = v.grid.copy()
    ed.rb_rot.setChecked(True)
    assert v.tool == "rot"
    left_drag(c + QPoint(200, 0), c + QPoint(200, 20))
    assert abs(v.grid.angle - g1.angle) > 0.1, "Rotation tool does not rotate the grid"
    assert abs(v.grid.cx - g1.cx) < 1e-9 and abs(v.grid.cell_w - g1.cell_w) < 1e-9

    g2 = v.grid.copy()
    ed.rb_zoom.setChecked(True)
    left_drag(c, c + QPoint(0, -40))                      # drag up = bigger
    assert v.grid.cell_w > g2.cell_w * 1.1, (v.grid.cell_w, g2.cell_w)
    left_drag(c, c + QPoint(0, 80))                       # drag down = smaller
    assert v.grid.cell_w < g2.cell_w * 1.1
    assert abs(v.grid.angle - g2.angle) < 1e-9
    print(f"tools OK: move / rotate ({v.grid.angle - g1.angle:+.2f} deg) / zoom")

    # wheel and right-drag still work as shortcuts
    w0 = v.grid.cell_w
    ev = QWheelEvent(QPointF(c), QPointF(v.mapToGlobal(c)), QPoint(0, 0), QPoint(0, 120),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(v, ev)
    assert 1.0 < v.grid.cell_w / w0 < 1.01
    a0 = v.grid.angle
    QTest.mousePress(v, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, c + QPoint(200, 0))
    QTest.mouseMove(v, c + QPoint(200, -20))
    QTest.mouseRelease(v, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, c + QPoint(200, -20))
    assert abs(v.grid.angle - a0) > 0.1
    ed.rb_move.setChecked(True)
    shot(win, "06_editor_moved")

    # --- default grid ~ printed sheet, page turn, alignment on the true grid, cutout settings
    def truth(k: int) -> extract.Grid:
        iw, ih = Image.open(scans[k]).size
        gcx, gcy = (lay.x0 + opts.cols * lay.cw / 2) * s, (lay.y0 + opts.rows * lay.ch / 2) * s
        a = math.radians(angles[k])
        dx, dy = gcx - iw / 2, gcy - ih / 2
        return extract.Grid(iw / 2 + dx * math.cos(a) + dy * math.sin(a),
                            ih / 2 - dx * math.sin(a) + dy * math.cos(a), -angles[k], lay.cw * s)

    rot_png = TMP / "scan_rot.png"
    Image.open(scans[1]).rotate(-90, expand=True).save(rot_png)       # page 2 arrived sideways
    files2 = [scans[0], str(rot_png)]
    scp.load(files2, extract.expand_inputs(files2), 3, 2, ratio)
    ed = scp.editor
    d0 = ed.project.grids[0]
    assert abs(d0.cell_w - truth(0).cell_w) / truth(0).cell_w < 0.01
    ed.show_page(1)
    w1, h1 = ed._display(1)[1]
    assert w1 < h1
    ed.btn_rl.click()
    w1, h1 = ed._display(1)[1]
    assert w1 > h1 and ed.pages[1].turn == 270
    ed.project.grids[0], ed.project.grids[1] = truth(0), truth(1)
    ed.show_page(0)
    ed.sp_total.setValue(7)
    ed.sp_inset.setValue(3)

    # cell preview shows what will be extracted (checkerboard behind transparent areas)
    ed.sp_pcell.setValue(2)
    ed._update_cell_preview()
    assert ed.lbl_cell._pm is not None
    ed.chk_hide.setChecked(True)
    ed.sp_npt.setValue(8.0)
    ed.chk_bg.setChecked(True)
    ed.chk_crop.setChecked(True)
    ed._update_cell_preview()
    shot(win, "07_editor_cutout")
    assert ed.project.bg_remove and ed.project.crop and ed.project.hide_numbers

    # --- animation preview with cutout: RGBA frames, ping-pong, backgrounds, exports
    ed.btn_next_step.click()
    wait(lambda: scp.stack.currentWidget() is scp.preview and len(scp.preview.frames) == 7, what="preview")
    pv = scp.preview
    assert all(f.mode == "RGBA" for f in pv.frames) and len({f.size for f in pv.frames}) == 1
    assert pv.has_alpha()
    pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData("gif"))
    assert "Transparency is kept" in pv.lbl_note.text()
    pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData("mp4"))
    assert "flattened" in pv.lbl_note.text()
    shot(win, "08_preview_checker")
    first_checker = pv.qframes[0].pixelColor(0, 0).name()
    pv.cb_bg.setCurrentIndex(pv.cb_bg.findData("green"))
    assert pv.qframes[0].pixelColor(0, 0).name() == "#00b140" != first_checker
    shot(win, "09_preview_green")
    pv.cb_bg.setCurrentIndex(pv.cb_bg.findData("checker"))

    pv.cb_mode.setCurrentIndex(pv.cb_mode.findData("pingpong"))
    assert pv.order == playback.order(7, "pingpong") and len(pv.order) == 12
    seen_idx = set()
    t0 = time.time()
    while len(seen_idx) < 12 and time.time() - t0 < 10:
        seen_idx.add(pv.i)
        app.processEvents()
        time.sleep(0.005)
    pv.cb_mode.setCurrentIndex(pv.cb_mode.findData("once"))
    pv.i = 0
    pv.sp_fps.setValue(30)
    pv.play()
    wait(lambda: not pv.timer.isActive(), what="play once stops")
    assert pv.i == len(pv.order) - 1
    pv.cb_mode.setCurrentIndex(pv.cb_mode.findData("pingpong"))
    assert len(pv.playback_frames()) == 12
    print("playback: once stops, ping-pong plays 7 -> 12 positions")

    for fmt, ext in (("gif", ".gif"), ("webm", ".webm"), ("mp4", ".mp4")):
        out = TMP / f"anim{ext}"
        pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData(fmt))
        QFileDialog.getSaveFileName = staticmethod(lambda *a, _o=out, **k: (str(_o), ""))
        pv._export()
        wait(lambda: out.exists() and out.stat().st_size > 0 and not busy(), what=f"export {fmt}")
        print("export", fmt, out.stat().st_size // 1024, "KB")
    g = Image.open(TMP / "anim.gif")
    assert g.n_frames == 12, g.n_frames                   # ping-pong exported as played
    g.seek(5)
    assert g.convert("RGBA").getpixel((0, 0))[3] == 0, "GIF lost transparency"
    pngdir = TMP / "pngs"
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(pngdir))
    pv.cb_fmt.setCurrentIndex(pv.cb_fmt.findData("png"))
    pv._export()
    wait(lambda: len(list(pngdir.glob("*.png"))) == 12 and not busy(), what="png export")
    assert Image.open(sorted(pngdir.glob("*.png"))[0]).mode == "RGBA"

    # --- project round trip: new settings are restored with the same files
    ed.project.grids[0].cx += 5.0
    marker = ed.project.grids[0].cx
    scp.save()
    scp.load(files2, extract.expand_inputs(files2), 3, 2, ratio)
    prj = scp.editor.project
    assert abs(prj.grids[0].cx - marker) < 1e-6 and prj.total == 7
    assert scp.editor.pages[1].turn == 270
    assert prj.bg_remove and prj.crop and prj.hide_numbers and prj.playback == "pingpong"
    print("project restored from", store.data_dir() / "projects")

    check_english(win)
    win.close()
    assert (store.config_dir() / "settings.json").exists()
    print("OK — screenshots in", SHOTS)


if __name__ == "__main__":
    main()
