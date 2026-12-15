"""Image sequence (or blank frames) -> printable grid sheet (PDF)."""

from __future__ import annotations

import io
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pymupdf
from PIL import Image

PRINT_DPI = 300
MM = 72 / 25.4  # points per millimetre
PAPERS_MM = {"A3": (297, 420), "A4": (210, 297), "A5": (148, 210), "Letter": (215.9, 279.4)}

# A frame is the path of an image, or None for an empty cell to draw in
# (blank sheets for animating on paper from scratch).
Frame = Path | None


@dataclass
class SheetOptions:
    cols: int = 3
    rows: int = 2
    paper: str = "A4"
    orientation: str = "auto"          # auto | portrait | landscape
    margin_mm: float = 10.0
    color: tuple = (128, 128, 128)     # colour of the grid AND of the numbers
    line_width: float = 0.5            # pt
    numbers: bool = True
    font_size: float = 8.0             # pt, monospaced font (Courier)
    footer: bool = True                # settings in the footer (useful when re-scanning)

    @classmethod
    def from_dict(cls, d: dict) -> "SheetOptions":
        o = cls()
        for k, v in (d or {}).items():
            if hasattr(o, k):
                setattr(o, k, tuple(v) if k == "color" else v)
        o.cols = max(1, int(o.cols))
        o.rows = max(1, int(o.rows))
        if o.paper not in PAPERS_MM:
            o.paper = "A4"
        return o

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["color"] = list(self.color)
        return d

    @property
    def per_page(self) -> int:
        return self.cols * self.rows


@dataclass
class Layout:
    page_w: float
    page_h: float
    x0: float
    y0: float
    cw: float
    ch: float
    orientation: str

    def cell_rect(self, col: int, row: int) -> pymupdf.Rect:
        x, y = self.x0 + col * self.cw, self.y0 + row * self.ch
        return pymupdf.Rect(x, y, x + self.cw, y + self.ch)


def pages_needed(n_frames: int, o: SheetOptions) -> int:
    return math.ceil(n_frames / o.per_page) if n_frames > 0 else 0


def compute_layout(o: SheetOptions, ratio: float) -> Layout:
    """Centred grid; cells of aspect `ratio` (width/height) as large as possible."""
    w_mm, h_mm = PAPERS_MM[o.paper]
    orients = ("portrait", "landscape") if o.orientation == "auto" else (o.orientation,)
    best = None
    for orient in orients:
        pw, ph = (w_mm, h_mm) if orient == "portrait" else (h_mm, w_mm)
        pw, ph = pw * MM, ph * MM
        aw, ah = pw - 2 * o.margin_mm * MM, ph - 2 * o.margin_mm * MM
        if aw <= 0 or ah <= 0:
            raise ValueError("Margins are too large for this page size.")
        cw = min(aw / o.cols, ah / o.rows * ratio)
        ch = cw / ratio
        lay = Layout(pw, ph, (pw - o.cols * cw) / 2, (ph - o.rows * ch) / 2, cw, ch, orient)
        if best is None or lay.cw > best.cw:
            best = lay
    return best


@lru_cache(maxsize=512)
def _prepared(path: str, mtime: float, max_w: int, max_h: int):
    """Image reduced to the useful resolution (or None if the file can be inserted as is)."""
    with Image.open(path) as im:
        im.load()
        s = min(max_w / im.width, max_h / im.height)
        if s > 0.8:
            return None
        im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
        buf = io.BytesIO()
        if Path(path).suffix.lower() in (".jpg", ".jpeg") and im.mode in ("RGB", "L"):
            im.save(buf, "JPEG", quality=92)
        else:
            im.save(buf, "PNG")
        return buf.getvalue()


def _draw_page(page, lay: Layout, o: SheetOptions, ratio: float, items: list, first_number: int,
               page_no: int, n_pages: int, dpi: int) -> None:
    col01 = tuple(c / 255 for c in o.color)
    for k, path in enumerate(items):
        if path is None:
            continue
        rect = lay.cell_rect(k % o.cols, k // o.cols)
        max_w = max(1, int(lay.cw / 72 * dpi))
        max_h = max(1, int(lay.ch / 72 * dpi))
        data = _prepared(str(path), os.path.getmtime(path), max_w, max_h)
        if data is None:
            page.insert_image(rect, filename=str(path), keep_proportion=True)
        else:
            page.insert_image(rect, stream=data, keep_proportion=True)

    # Grid lines (full grid, even on a partial last page), then a cross over every
    # unused cell so nobody draws in a cell that will not be part of the animation.
    sh = page.new_shape()
    gx0, gy0 = lay.x0, lay.y0
    gx1, gy1 = lay.x0 + o.cols * lay.cw, lay.y0 + o.rows * lay.ch
    for i in range(o.cols + 1):
        x = lay.x0 + i * lay.cw
        sh.draw_line((x, gy0), (x, gy1))
    for j in range(o.rows + 1):
        y = lay.y0 + j * lay.ch
        sh.draw_line((gx0, y), (gx1, y))
    for k in range(len(items), o.per_page):
        r = lay.cell_rect(k % o.cols, k // o.cols)
        sh.draw_line((r.x0, r.y0), (r.x1, r.y1))
        sh.draw_line((r.x1, r.y0), (r.x0, r.y1))
    sh.finish(color=col01, width=o.line_width)
    sh.commit()

    # Numbers: monospaced font, top-left corner of the cell ([0,0]).
    if o.numbers:
        fs = o.font_size
        off = o.line_width / 2
        for k in range(len(items)):
            r = lay.cell_rect(k % o.cols, k // o.cols)
            page.insert_text((r.x0 + off, r.y0 + off + fs * 0.8), str(first_number + k),
                             fontname="cour", fontsize=fs, color=col01)

    if o.footer and o.margin_mm >= 5:
        page.insert_text(
            (gx0, gy1 + 10),
            f"Cellulo | {o.cols}x{o.rows} | ratio {ratio:.3f} | page {page_no}/{n_pages}",
            fontname="cour", fontsize=6, color=col01)


def _page_items(frames: list, o: SheetOptions, page_idx: int):
    start = page_idx * o.per_page
    return frames[start:start + o.per_page], start + 1


def build_pdf(frames: list[Frame], o: SheetOptions, ratio: float, out: Path,
              progress=None, dpi: int = PRINT_DPI) -> int:
    """Write the sheet to `out`; return the number of pages."""
    n_pages = pages_needed(len(frames), o)
    if n_pages == 0:
        raise ValueError("Nothing to print.")
    lay = compute_layout(o, ratio)
    doc = pymupdf.open()
    doc.set_metadata({"title": "Cellulo", "creator": "Cellulo", "producer": "Cellulo"})
    for p in range(n_pages):
        page = doc.new_page(width=lay.page_w, height=lay.page_h)
        items, first = _page_items(frames, o, p)
        _draw_page(page, lay, o, ratio, items, first, p + 1, n_pages, dpi)
        if progress:
            progress(p + 1, n_pages)
    doc.save(str(out), deflate=True, garbage=3)
    doc.close()
    return n_pages


def render_page_png(frames: list[Frame], o: SheetOptions, ratio: float, page_idx: int,
                    dpi: int = 110) -> bytes:
    """Preview of one page (PNG): same drawing code as the final PDF, at low resolution."""
    n_pages = pages_needed(len(frames), o)
    lay = compute_layout(o, ratio)
    doc = pymupdf.open()
    page = doc.new_page(width=lay.page_w, height=lay.page_h)
    items, first = _page_items(frames, o, page_idx)
    _draw_page(page, lay, o, ratio, items, first, page_idx + 1, n_pages, dpi)
    png = page.get_pixmap(dpi=dpi).tobytes("png")
    doc.close()
    return png
