"""Scans d'un damier -> images de l'animation."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 400_000_000
SCAN_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


class ScanInputError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class PageRef:
    """Une page de scan : une image seule, ou une page de PDF contenant une unique image."""
    path: str
    pdf_page: int | None = None   # None = fichier image
    xref: int = 0
    rotation: int = 0   # rotation (/Rotate) déclarée par la page PDF
    turn: int = 0       # quart(s) de tour choisi(s) par l'utilisateur, en degrés horaires (0/90/180/270)

    @property
    def label(self) -> str:
        name = Path(self.path).name
        return name if self.pdf_page is None else f"{name} p.{self.pdf_page + 1}"

    def load(self) -> Image.Image:
        """Charge l'image telle quelle (RGB), sans rééchantillonnage ; seules les rotations par quarts de tour sont appliquées."""
        if self.pdf_page is None:
            with Image.open(self.path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
        else:
            with pymupdf.open(self.path) as doc:
                info = doc.extract_image(self.xref)
            with Image.open(io.BytesIO(info["image"])) as im:
                im = im.convert("RGB")
            if self.rotation:
                im = im.rotate(-self.rotation, expand=True)
        if self.turn % 360:
            im = im.rotate(-(self.turn % 360), expand=True)   # PIL tourne dans le sens anti-horaire
        return im


def _check_pdf(path: Path) -> tuple[list[PageRef], list[str]]:
    pages, problems = [], []
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # fichier corrompu, chiffré…
        return [], [f"{path.name} : PDF illisible ({e})"]
    with doc:
        if doc.needs_pass:
            return [], [f"{path.name} : PDF protégé par mot de passe"]
        for i, page in enumerate(doc):
            where = f"{path.name}, page {i + 1}"
            placed = page.get_image_info(xrefs=True)
            if len(placed) != 1 or not placed[0].get("xref"):
                problems.append(f"{where} : {len(placed)} image(s) au lieu d'une seule")
                continue
            extras = []
            if page.get_text("text").strip():
                extras.append("du texte")
            if page.get_drawings():
                extras.append("des tracés vectoriels")
            if page.first_annot is not None:
                extras.append("des annotations")
            if extras:
                problems.append(f"{where} : contient aussi {' et '.join(extras)}")
                continue
            pages.append(PageRef(str(path), i, placed[0]["xref"], page.rotation))
    return pages, problems


def expand_inputs(files: list[str]) -> list[PageRef]:
    """Transforme la liste de fichiers (PDF, images) en liste ordonnée de pages.

    Un PDF n'est accepté que si chaque page contient exactement une image et rien d'autre.
    Lève ScanInputError listant tous les problèmes.
    """
    pages: list[PageRef] = []
    problems: list[str] = []
    for f in files:
        p = Path(f)
        ext = p.suffix.lower()
        if ext == ".pdf":
            ps, pb = _check_pdf(p)
            pages += ps
            problems += pb
        elif ext in SCAN_EXTS:
            pages.append(PageRef(str(p)))
        else:
            problems.append(f"{p.name} : format non pris en charge")
    if not problems and not pages:
        problems.append("Aucune page à traiter.")
    if problems:
        raise ScanInputError(problems)
    return pages


# --- Géométrie de la grille -------------------------------------------------

@dataclass
class Params:
    cols: int
    rows: int
    ratio: float          # largeur / hauteur d'une case
    inset: float = 0.02   # marge intérieure rognée, en fraction de la taille de la case
    total: int = 0        # nombre d'images réellement utiles (0 = toutes)


@dataclass
class Grid:
    """Grille posée sur une page : centre (px de l'image), angle (degrés, sens horaire), largeur de case (px)."""
    cx: float
    cy: float
    angle: float
    cell_w: float

    def to_dict(self) -> dict:
        return {"cx": self.cx, "cy": self.cy, "angle": self.angle, "cell_w": self.cell_w}

    @classmethod
    def from_dict(cls, d: dict) -> "Grid":
        return cls(float(d["cx"]), float(d["cy"]), float(d["angle"]), float(d["cell_w"]))

    def copy(self) -> "Grid":
        return Grid(self.cx, self.cy, self.angle, self.cell_w)


def default_grid(img_w: int, img_h: int, p: Params, fill: float = 0.9) -> Grid:
    """Grille de départ : celle qu'imprime Cellulo (A4, marges 10 mm) posée au centre de la page,
    avec l'orientation de l'image ; sinon une grille remplissant 90 % de la page."""
    from .sheet import SheetOptions, compute_layout   # import tardif : évite une dépendance circulaire
    try:
        lay = compute_layout(SheetOptions(cols=p.cols, rows=p.rows,
                                          orientation="landscape" if img_w > img_h else "portrait"), p.ratio)
        return Grid(img_w / 2, img_h / 2, 0.0, lay.cw * img_w / lay.page_w)
    except ValueError:
        cw = min(img_w * fill / p.cols, img_h * fill * p.ratio / p.rows)
        return Grid(img_w / 2, img_h / 2, 0.0, cw)


def local_to_image(g: Grid, x: float, y: float) -> tuple[float, float]:
    a = math.radians(g.angle)
    c, s = math.cos(a), math.sin(a)
    return g.cx + c * x - s * y, g.cy + s * x + c * y


def cell_origin_local(g: Grid, p: Params, col: int, row: int) -> tuple[float, float]:
    """Coin supérieur gauche de la case, dans le repère de la grille (origine = centre)."""
    ch = g.cell_w / p.ratio
    return (-p.cols * g.cell_w / 2 + col * g.cell_w,
            -p.rows * ch / 2 + row * ch)


def crop_cell(img: Image.Image, g: Grid, p: Params, col: int, row: int) -> Image.Image:
    """Découpe la case (col,row) redressée, à l'échelle du scan, en rognant la marge intérieure."""
    cw, ch = g.cell_w, g.cell_w / p.ratio
    ox, oy = cell_origin_local(g, p, col, row)
    ox += cw * p.inset
    oy += ch * p.inset
    out_w = max(1, round(cw * (1 - 2 * p.inset)))
    out_h = max(1, round(ch * (1 - 2 * p.inset)))
    x0, y0 = local_to_image(g, ox, oy)
    a = math.radians(g.angle)
    c, s = math.cos(a), math.sin(a)
    return img.transform((out_w, out_h), Image.AFFINE, (c, -s, x0, s, c, y0),
                         resample=Image.BICUBIC, fillcolor=(255, 255, 255))


def frame_total(n_pages: int, p: Params) -> int:
    cap = n_pages * p.cols * p.rows
    return min(p.total, cap) if p.total > 0 else cap


def extract_all(pages: list[PageRef], grids: list[Grid], p: Params, progress=None) -> list[Image.Image]:
    """Découpe toutes les cases utiles, dans l'ordre gauche->droite puis haut->bas, page après page."""
    total = frame_total(len(pages), p)
    per = p.cols * p.rows
    frames: list[Image.Image] = []
    for pi, (ref, g) in enumerate(zip(pages, grids)):
        if pi * per >= total:
            break
        img = ref.load()
        for k in range(per):
            n = pi * per + k
            if n >= total:
                break
            frames.append(crop_cell(img, g, p, k % p.cols, k // p.cols))
        img.close()
        if progress:
            progress(pi + 1, len(pages))
    return frames
