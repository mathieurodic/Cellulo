"""Background removal ("cutout") and subject cropping for extracted frames."""

from __future__ import annotations

import numpy as np
from PIL import Image


def estimate_paper(img: Image.Image) -> tuple[int, int, int]:
    """Estimate the paper colour: median of the brightest 40 % of pixels (ink is dark, paper is bright)."""
    small = img.convert("RGB")
    small.thumbnail((160, 160))
    a = np.asarray(small, dtype=np.float32).reshape(-1, 3)
    luma = a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    bright = a[luma >= np.percentile(luma, 60)]
    r, g, b = np.median(bright, axis=0)
    return int(round(r)), int(round(g)), int(round(b))


def remove_background(img: Image.Image, paper: tuple[int, int, int],
                      tolerance: float, softness: float) -> Image.Image:
    """Return an RGBA image where pixels close to `paper` become transparent.

    `tolerance` and `softness` are percentages (0-100) of the 0-255 range:
    distance <= tolerance -> fully transparent, then alpha ramps up over `softness`.
    Edge pixels are "decontaminated" (paper colour removed from the blend) to avoid white halos.
    """
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    p = np.array(paper, dtype=np.float32)
    dist = np.abs(a - p).max(axis=2)
    t = tolerance * 2.55
    s = max(softness * 2.55, 1.0)
    alpha = np.clip((dist - t) / s, 0.0, 1.0)[..., None]
    fg = np.where(alpha > 0.01, (a - (1.0 - alpha) * p) / np.maximum(alpha, 0.01), a)
    rgba = np.concatenate([np.clip(fg, 0, 255), alpha * 255.0], axis=2)
    return Image.fromarray(np.rint(rgba).astype(np.uint8), "RGBA")


def subject_bbox(frames: list[Image.Image], threshold: int = 24) -> tuple[int, int, int, int] | None:
    """Union of the bounding boxes of the non-transparent pixels over all RGBA frames."""
    box = None
    for f in frames:
        mask = f.getchannel("A").point(lambda v: 255 if v > threshold else 0)
        b = mask.getbbox()
        if b is None:
            continue
        box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]),
                                     max(box[2], b[2]), max(box[3], b[3]))
    return box


def padded(box: tuple[int, int, int, int], pad_pct: float, size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = box[2] - box[0], box[3] - box[1]
    px, py = round(w * pad_pct / 100), round(h * pad_pct / 100)
    return (max(0, box[0] - px), max(0, box[1] - py),
            min(size[0], box[2] + px), min(size[1], box[3] + py))


def checkerboard(size: tuple[int, int], square: int = 12) -> Image.Image:
    """Grey checkerboard used to display transparency."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    light = ((xx // square + yy // square) % 2 == 0)
    a = np.where(light, 235, 200).astype(np.uint8)
    return Image.fromarray(np.stack([a, a, a], axis=2), "RGB")


def flatten(img: Image.Image, background) -> Image.Image:
    """Composite an RGBA image onto a colour (tuple) or onto a checkerboard (background == 'checker')."""
    if img.mode != "RGBA":
        return img.convert("RGB")
    bg = checkerboard(img.size) if background == "checker" else Image.new("RGB", img.size, tuple(background))
    bg.paste(img, mask=img.getchannel("A"))
    return bg
