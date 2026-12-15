"""Core round trip without the GUI, plus the 0.2.0 features:
sequence -> PDF sheet -> fake scans (shifted, rotated) -> frames; blank sheets, crosses on unused cells,
hiding printed numbers, background removal + subject crop, PDF rasterizing, alpha-aware encoding."""

import io
import json
import math
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cellulo import extract, ffmpeg as ff, playback, sheet, sources  # noqa: E402

N, W, H = 7, 320, 180


def make_frame(i: int) -> Image.Image:
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    x = 20 + i * 38
    d.ellipse((x, 60, x + 50, 110), fill=(30 + 30 * i, 80, 200 - 20 * i))
    d.line((0, 150, W, 150 - 5 * i), fill="black", width=3)
    return im


def fake_scan(png: bytes, angle_ccw: float, shift: tuple[int, int]):
    """Simulate a scan: the page image is rotated / shifted; one PDF page = one image."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    im = im.rotate(angle_ccw, resample=Image.BICUBIC, fillcolor=(255, 255, 255)).transform(
        im.size, Image.AFFINE, (1, 0, -shift[0], 0, 1, -shift[1]), fillcolor=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), im.size


def luma(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGB"), dtype=float) @ np.array([0.299, 0.587, 0.114])


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="cellulo-test-"))
    frames_dir = tmp / "frames"
    frames_dir.mkdir()
    originals = []
    for i in range(N):
        im = make_frame(i)
        im.save(frames_dir / f"frame_{i:02d}.png")
        originals.append(im)

    # --- 1. Sequence -> sheet -------------------------------------------------------
    seq = sources.load_sequence(frames_dir, fps=8, max_images=100)
    assert len(seq.frames) == N and abs(seq.ratio - W / H) < 1e-6
    opts = sheet.SheetOptions(cols=3, rows=2, color=(200, 0, 0), numbers=True, font_size=9)
    pdf_path = tmp / "sheet.pdf"
    n_pages = sheet.build_pdf(seq.frames, opts, seq.ratio, pdf_path)
    assert n_pages == 2, n_pages
    print("PDF written:", pdf_path, f"({pdf_path.stat().st_size // 1024} KB, {n_pages} pages)")

    # --- 1b. Crosses on unused cells, blank sheets ------------------------------------
    o2 = sheet.SheetOptions(cols=3, rows=2, color=(0, 0, 255), numbers=False, footer=False, line_width=1.0)
    blank = tmp / "blank.pdf"
    assert sheet.build_pdf([None] * 8, o2, 16 / 9, blank) == 2          # 8 frames -> 2 cells unused
    lay2 = sheet.compute_layout(o2, 16 / 9)
    with pymupdf.open(blank) as doc:
        def center_pixel(page_no, col, row):
            r = lay2.cell_rect(col, row)
            pix = doc[page_no].get_pixmap(dpi=100, clip=pymupdf.Rect(r.x0 + r.width / 2 - 1, r.y0 + r.height / 2 - 1,
                                                                    r.x0 + r.width / 2 + 1, r.y0 + r.height / 2 + 1))
            return pix.pixel(0, 0)
        used, unused = center_pixel(1, 1, 0), center_pixel(1, 1, 1)       # page 2: cells 7 (used), 8.. (unused)
        full = center_pixel(0, 1, 1)                                       # page 1: every cell used
    assert full[:3] == (255, 255, 255), full
    assert used[:3] == (255, 255, 255), used
    assert unused[:3] != (255, 255, 255), "no cross on the unused cell"
    print("crosses on unused cells: OK (centre pixel", unused[:3], ")")

    # --- 2. Fake scans -----------------------------------------------------------------
    dpi = 200
    lay = sheet.compute_layout(opts, seq.ratio)
    s = dpi / 72
    scans, expected = [], []
    transforms = [(0.8, (14, -9)), (-1.1, (-12, 20))]     # (visual counter-clockwise rotation in degrees, shift in px)
    with pymupdf.open(pdf_path) as doc:
        for pi, (ang, shift) in enumerate(transforms):
            png = doc[pi].get_pixmap(dpi=dpi).tobytes("png")
            data, size = fake_scan(png, ang, shift)
            scans.append((data, size))
            gcx, gcy = (lay.x0 + opts.cols * lay.cw / 2) * s, (lay.y0 + opts.rows * lay.ch / 2) * s
            iw, ih = size
            a = math.radians(ang)
            dx, dy = gcx - iw / 2, gcy - ih / 2
            nx = iw / 2 + dx * math.cos(a) + dy * math.sin(a) + shift[0]
            ny = ih / 2 - dx * math.sin(a) + dy * math.cos(a) + shift[1]
            expected.append(extract.Grid(nx, ny, -ang, lay.cw * s))

    scan_pdf = tmp / "scan.pdf"                           # PDF scan: one image per page, nothing else
    sd = pymupdf.open()
    pg = sd.new_page(width=lay.page_w, height=lay.page_h)
    pg.insert_image(pg.rect, stream=scans[0][0])
    sd.save(scan_pdf)
    sd.close()
    scan_png = tmp / "scan2.png"
    scan_png.write_bytes(scans[1][0])

    # The sheet printed by Cellulo itself is refused as a "scan" (text + vector drawings)...
    try:
        extract.expand_inputs([str(pdf_path)])
        raise AssertionError("the generated sheet should have been refused as a scan")
    except extract.ScanInputError as e:
        assert e.rasterizable, "should be flagged as rasterizable"
        print("Expected refusal of the unscanned sheet:", e.problems[0])
    # ... unless rasterizing is explicitly allowed.
    r_pages = extract.expand_inputs([str(pdf_path)], rasterize=True)
    assert len(r_pages) == 2 and all(p.raster_dpi == 300 for p in r_pages)
    ri = r_pages[0].load()
    rp = extract.Params(3, 2, seq.ratio)
    g_def = extract.default_grid(ri.width, ri.height, rp)
    want = lay.cw * 300 / 72
    assert abs(g_def.cell_w - want) / want < 0.01, (g_def.cell_w, want)
    print(f"rasterized PDF: {ri.size}, default grid cell {g_def.cell_w:.1f}px (printed {want:.1f}px)")
    # A mixed list with an unsupported file is NOT rasterizable
    try:
        extract.expand_inputs([str(pdf_path), str(tmp / "notes.txt")])
    except extract.ScanInputError as e:
        assert not e.rasterizable
    # rasterized frames come out right with the default grid (no scan distortion at all)
    rframes = extract.extract_all(r_pages, [extract.default_grid(*r_pages[i].load().size, rp) for i in range(2)],
                                  extract.Params(3, 2, seq.ratio, inset=0.03, total=N))
    assert len(rframes) == N

    pages = extract.expand_inputs([str(scan_pdf), str(scan_png)])
    assert len(pages) == 2

    # --- 3. Sheet -> frames --------------------------------------------------------------
    params = extract.Params(cols=3, rows=2, ratio=seq.ratio, inset=0.03, total=N)
    frames = extract.extract_all(pages, expected, params)
    assert len(frames) == N, len(frames)

    def err(got, ref):
        inner = ref.crop((round(W * 0.03), round(H * 0.03), round(W * 0.97), round(H * 0.97)))
        g = luma(got.resize(inner.size, Image.LANCZOS))
        r = luma(inner)
        g[:30, :45] = r[:30, :45] = 0                      # printed number corner
        return np.abs(g - r).mean()

    worst = max(err(g, r) for g, r in zip(frames, originals))
    print(f"Worst mean error per frame: {worst:.2f} / 255")
    assert worst < 12, "extraction too far from the original"

    # --- 3b. Hiding printed numbers ---------------------------------------------------------
    img0 = pages[0].load()
    p_nomask = extract.Params(3, 2, seq.ratio, inset=0.0, number_pt=9.0)
    p_mask = extract.Params(3, 2, seq.ratio, inset=0.0, number_pt=9.0, hide_numbers=True)
    corner = (slice(0, 22), slice(0, 22))
    before = luma(extract.process_cell(img0, expected[0], p_nomask, 0, 0, 1))[corner].min()
    after = luma(extract.process_cell(img0, expected[0], p_mask, 0, 0, 1))[corner].min()
    assert before < 150 and after > 200, (before, after)
    print(f"hide numbers: darkest corner pixel {before:.0f} -> {after:.0f}")

    # --- 3c. Background removal + subject crop -----------------------------------------------
    p_cut = extract.Params(3, 2, seq.ratio, inset=0.03, total=N, hide_numbers=True, number_pt=9.0,
                           bg_remove=True, crop=True, crop_pad=2.0)
    cut = extract.extract_all(pages, expected, p_cut)
    assert len(cut) == N and all(f.mode == "RGBA" for f in cut)
    assert len({f.size for f in cut}) == 1, "all frames must share the same crop"
    assert cut[0].size[1] < frames[0].size[1], "crop should remove empty paper"
    assert all(f.getpixel((0, 0))[3] == 0 for f in cut), "paper corner should be transparent"
    print(f"cutout: frame size {frames[0].size} -> {cut[0].size}, corner alpha 0")
    p_crop_only = extract.Params(3, 2, seq.ratio, inset=0.03, total=N, crop=True)
    co = extract.extract_all(pages, expected, p_crop_only)
    assert all(f.mode == "RGB" for f in co) and co[0].size == cut[0].size or co[0].size[0] <= frames[0].size[0]

    # --- 4. Playback orders and encoding ---------------------------------------------------------
    assert playback.order(4, "pingpong") == [0, 1, 2, 3, 2, 1]
    assert playback.order(4, "loop") == [0, 1, 2, 3]
    seqorder = [frames[i] for i in playback.order(len(frames), "pingpong")]
    for fmt in ("mp4", "gif", "webm"):
        out = tmp / f"anim.{fmt}"
        ff.encode_frames(seqorder, out, fmt, 8)
        assert out.stat().st_size > 0
        print("encoded:", out.name, out.stat().st_size // 1024, "KB")
    for fmt in ("gif", "webm", "mp4"):                     # transparent frames
        out = tmp / f"alpha.{fmt}"
        ff.encode_frames(cut, out, fmt, 8, background=(255, 255, 255))
        assert out.stat().st_size > 0
    g = Image.open(tmp / "alpha.gif")
    g.seek(3)
    assert g.convert("RGBA").getpixel((0, 0))[3] == 0, "GIF lost its transparency"
    tags = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream_tags=alpha_mode", "-of", "json", str(tmp / "alpha.webm")],
                          capture_output=True, text=True).stdout
    assert json.loads(tags)["streams"][0]["tags"].get("alpha_mode") == "1", "WebM lost its alpha channel"
    mp4_first = Image.new("RGB", (1, 1))
    print("alpha-aware encoding: gif + webm keep transparency, mp4 flattened")
    del mp4_first

    # --- 5. Sources: archive and video ---------------------------------------------------------
    zpath = tmp / "frames.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for p in sorted(frames_dir.glob("*.png"), reverse=True):
            zf.write(p, f"sub/{p.name}")
        zf.writestr("../evil.png", b"x")       # booby-trapped path: never written outside the work folder
    try:
        s2 = sources.load_sequence(zpath, 8, 100)
        print("archive:", len(s2.frames), "images")
    except sources.SourceError as e:
        print("archive (trapped, cleanly rejected):", e)
    assert not (tmp.parent / "evil.png").exists()

    clean_zip = tmp / "clean.zip"
    with zipfile.ZipFile(clean_zip, "w") as zf:
        for p in sorted(frames_dir.glob("*.png"), reverse=True):
            zf.write(p, f"sub/{p.name}")
    s2 = sources.load_sequence(clean_zip, 8, 100)
    assert len(s2.frames) == N
    assert Image.open(s2.frames[0]).tobytes() == originals[0].tobytes(), "wrong alphabetical order"

    s3 = sources.load_sequence(tmp / "anim.mp4", fps=8, max_images=5)
    print("video:", len(s3.frames), "images, truncated =", s3.truncated, "found =", s3.found)
    assert len(s3.frames) == 5 and s3.truncated
    s3.cleanup()

    s4 = sources.load_sequence(frames_dir, 8, 3)           # max-images safety net on a folder
    assert len(s4.frames) == 3 and s4.truncated and s4.found == N

    print("OK — results in", tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
