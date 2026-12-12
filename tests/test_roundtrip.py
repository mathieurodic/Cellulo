"""Aller-retour sans interface : séquence -> damier PDF -> faux scans (décalés, pivotés) -> séquence."""

import io
import math
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cellulo import extract, ffmpeg as ff, sheet, sources  # noqa: E402

N, W, H = 7, 320, 180


def make_frame(i: int) -> Image.Image:
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    x = 20 + i * 38
    d.ellipse((x, 60, x + 50, 110), fill=(30 + 30 * i, 80, 200 - 20 * i))
    d.line((0, 150, W, 150 - 5 * i), fill="black", width=3)
    d.text((8, 8), f"f{i}", fill="black")
    return im


def fake_scan(png: bytes, angle_ccw: float, shift: tuple[int, int], dest: Path) -> pymupdf.Document:
    """Simule un scan : l'image de la page est tournée/décalée ; une page PDF = une image."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    im = im.rotate(angle_ccw, resample=Image.BICUBIC, fillcolor=(255, 255, 255)).transform(
        im.size, Image.AFFINE, (1, 0, -shift[0], 0, 1, -shift[1]), fillcolor=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), im.size


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="cellulo-test-"))
    frames_dir = tmp / "frames"
    frames_dir.mkdir()
    originals = []
    for i in range(N):
        im = make_frame(i)
        im.save(frames_dir / f"frame_{i:02d}.png")
        originals.append(im)

    # --- 1. Séquence -> damier ------------------------------------------------
    seq = sources.load_sequence(frames_dir, fps=8, max_images=100)
    assert len(seq.frames) == N and abs(seq.ratio - W / H) < 1e-6
    opts = sheet.SheetOptions(cols=3, rows=2, color=(200, 0, 0), numbers=True, font_size=9)
    pdf_path = tmp / "damier.pdf"
    n_pages = sheet.build_pdf(seq.frames, opts, seq.ratio, pdf_path)
    assert n_pages == 2, n_pages
    print("PDF généré :", pdf_path, f"({pdf_path.stat().st_size // 1024} Ko, {n_pages} pages)")

    # --- 2. Faux scans --------------------------------------------------------
    dpi = 200
    lay = sheet.compute_layout(opts, seq.ratio)
    scans, expected = [], []
    transforms = [(0.8, (14, -9)), (-1.1, (-12, 20))]   # (rotation visuelle anti-horaire °, décalage px)
    with pymupdf.open(pdf_path) as doc:
        for pi, (ang, shift) in enumerate(transforms):
            png = doc[pi].get_pixmap(dpi=dpi).tobytes("png")
            data, size = fake_scan(png, ang, shift, tmp)
            scans.append((data, size))
            # grille attendue : centre de la grille imprimée, tourné autour du centre de l'image
            s = dpi / 72
            gcx, gcy = (lay.x0 + opts.cols * lay.cw / 2) * s, (lay.y0 + opts.rows * lay.ch / 2) * s
            iw, ih = size
            a = math.radians(ang)       # PIL tourne anti-horaire à l'écran
            dx, dy = gcx - iw / 2, gcy - ih / 2
            # anti-horaire à l'écran (y vers le bas) : x' = dx cos + dy sin ; y' = -dx sin + dy cos
            nx = iw / 2 + dx * math.cos(a) + dy * math.sin(a) + shift[0]
            ny = ih / 2 - dx * math.sin(a) + dy * math.cos(a) + shift[1]
            expected.append(extract.Grid(nx, ny, -ang, lay.cw * s))

    # scan 1 = PDF (une image par page, rien d'autre) ; scan 2 = fichier image
    scan_pdf = tmp / "scan.pdf"
    sd = pymupdf.open()
    pg = sd.new_page(width=lay.page_w, height=lay.page_h)
    pg.insert_image(pg.rect, stream=scans[0][0])
    sd.save(scan_pdf)
    sd.close()
    scan_png = tmp / "scan2.png"
    scan_png.write_bytes(scans[1][0])

    # le PDF généré par Cellulo, lui, doit être REFUSÉ (texte + tracés)
    try:
        extract.expand_inputs([str(pdf_path)])
        raise AssertionError("le damier imprimé aurait dû être refusé comme scan")
    except extract.ScanInputError as e:
        print("Refus attendu du damier non scanné :", e.problems[0])

    pages = extract.expand_inputs([str(scan_pdf), str(scan_png)])
    assert len(pages) == 2

    # --- 3. Damier -> séquence --------------------------------------------------
    params = extract.Params(cols=3, rows=2, ratio=seq.ratio, inset=0.03, total=N)
    frames = extract.extract_all(pages, expected, params)
    assert len(frames) == N, len(frames)

    worst = 0.0
    for i, (got, ref) in enumerate(zip(frames, originals)):
        # on compare la partie centrale (la marge rognée + numéros exclus), redimensionnée
        gw, gh = got.size
        inner = ref.crop((round(W * 0.03), round(H * 0.03), round(W * 0.97), round(H * 0.97)))
        g = np.asarray(got.resize(inner.size, Image.LANCZOS).convert("L"), dtype=float)
        r = np.asarray(inner.convert("L"), dtype=float)
        # on ignore le coin du numéro (haut-gauche) et on tolère le flou de rééchantillonnage
        g[:25, :40] = r[:25, :40] = 0
        err = np.abs(g - r).mean()
        worst = max(worst, err)
        got.save(tmp / f"out_{i:02d}.png")
    print(f"Erreur moyenne max par image : {worst:.2f} / 255")
    assert worst < 12, "extraction trop éloignée de l'original"

    # --- 4. Encodage -------------------------------------------------------------
    for fmt in ("mp4", "gif", "webm"):
        out = tmp / f"anim.{fmt}"
        ff.encode_frames(frames, out, fmt, 8)
        assert out.stat().st_size > 0
        print("encodé :", out.name, out.stat().st_size // 1024, "Ko")

    # --- 5. Sources : archive et vidéo ---------------------------------------------
    zpath = tmp / "frames.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for p in sorted(frames_dir.glob("*.png"), reverse=True):
            zf.write(p, f"sub/{p.name}")
        zf.writestr("../evil.png", b"x")       # chemin piégé : ignoré car illisible, et jamais écrit hors dossier
    try:
        s2 = sources.load_sequence(zpath, 8, 100)
        print("archive :", len(s2.frames), "images")
    except sources.SourceError as e:
        print("archive (piégée, rejetée proprement) :", e)
    assert not (tmp.parent / "evil.png").exists()

    clean_zip = tmp / "clean.zip"
    with zipfile.ZipFile(clean_zip, "w") as zf:
        for p in sorted(frames_dir.glob("*.png"), reverse=True):
            zf.write(p, f"sub/{p.name}")
    s2 = sources.load_sequence(clean_zip, 8, 100)
    assert len(s2.frames) == N
    assert Image.open(s2.frames[0]).tobytes() == originals[0].tobytes(), "tri alphabétique faux"

    s3 = sources.load_sequence(tmp / "anim.mp4", fps=8, max_images=5)   # 7 images dans la vidéo
    print("vidéo :", len(s3.frames), "images, tronquée =", s3.truncated, "trouvées =", s3.found)
    assert len(s3.frames) == 5 and s3.truncated
    s3.cleanup()

    # garde-fou max images sur un dossier
    s4 = sources.load_sequence(frames_dir, 8, 3)
    assert len(s4.frames) == 3 and s4.truncated and s4.found == N

    print("OK — résultats dans", tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
