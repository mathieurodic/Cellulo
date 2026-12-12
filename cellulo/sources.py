"""Lecture d'une séquence d'images : dossier, archive ou vidéo."""

from __future__ import annotations

import re
import shutil
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

from . import ffmpeg as ff

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".gif", ".mpg", ".mpeg", ".wmv", ".flv"}
ZIP_EXTS = {".zip", ".cbz"}
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
MAX_MEMBER_BYTES = 500 * 1024 * 1024  # garde-fou contre les archives piégées

Image.MAX_IMAGE_PIXELS = 400_000_000  # scans haute définition


class SourceError(Exception):
    pass


def natural_key(s: str):
    """Tri alphabétique « naturel » : image2 avant image10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def is_archive(p: Path) -> bool:
    n = p.name.lower()
    return p.suffix.lower() in ZIP_EXTS or n.endswith(TAR_SUFFIXES)


@dataclass
class Sequence:
    frames: list[Path]
    ratio: float                      # largeur / hauteur de la première image
    description: str
    found: int = 0                    # nombre d'images trouvées avant troncature
    truncated: bool = False
    workdir: Path | None = field(default=None, repr=False)

    def cleanup(self) -> None:
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.workdir = None


def _is_image(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXTS


def _extract_archive(path: Path, dest: Path, limit: int) -> list[Path]:
    """Écrit les `limit`+1 premières images (ordre naturel) à plat dans dest.

    Les noms d'origine ne servent qu'au tri : on n'écrit que des fichiers
    numérotés, ce qui exclut toute sortie du dossier de destination.
    """
    dest.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir() and _is_image(i.filename)
                         and not Path(i.filename).name.startswith(".")]
                infos.sort(key=lambda i: natural_key(i.filename))
                for n, info in enumerate(infos[: limit + 1]):
                    if info.file_size > MAX_MEMBER_BYTES:
                        raise SourceError(f"Fichier trop volumineux dans l'archive : {info.filename}")
                    p = dest / f"{n:06d}{Path(info.filename).suffix.lower()}"
                    with zf.open(info) as src, open(p, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    out.append(p)
        elif tarfile.is_tarfile(path):
            with tarfile.open(path) as tf:
                members = [m for m in tf.getmembers() if m.isfile() and _is_image(m.name)
                           and not Path(m.name).name.startswith(".")]
                members.sort(key=lambda m: natural_key(m.name))
                for n, m in enumerate(members[: limit + 1]):
                    if m.size > MAX_MEMBER_BYTES:
                        raise SourceError(f"Fichier trop volumineux dans l'archive : {m.name}")
                    p = dest / f"{n:06d}{Path(m.name).suffix.lower()}"
                    f = tf.extractfile(m)
                    if f is None:
                        continue
                    with f, open(p, "wb") as dst:
                        shutil.copyfileobj(f, dst)
                    out.append(p)
        else:
            raise SourceError("Archive illisible (formats gérés : zip, tar, tar.gz, tar.bz2, tar.xz).")
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as e:
        raise SourceError(f"Archive illisible : {e}")
    return out


def _normalize(files: list[Path], outdir: Path) -> tuple[list[Path], list[tuple[int, int]]]:
    """Garantit des fichiers PNG/JPEG correctement orientés ; renvoie aussi leurs tailles."""
    outdir.mkdir(parents=True, exist_ok=True)
    result, sizes = [], []
    for i, p in enumerate(files):
        try:
            with Image.open(p) as im:
                orient = im.getexif().get(0x0112, 1)
                if p.suffix.lower() in {".png", ".jpg", ".jpeg"} and orient in (1, None):
                    result.append(p)
                    sizes.append(im.size)
                    continue
                im2 = ImageOps.exif_transpose(im)
                if im2.mode not in ("RGB", "RGBA", "L"):
                    im2 = im2.convert("RGB")
                q = outdir / f"{i:06d}.png"
                im2.save(q)
                result.append(q)
                sizes.append(im2.size)
        except OSError as e:
            raise SourceError(f"Image illisible : {p.name} ({e})")
    return result, sizes


def load_sequence(src: Path, fps: float, max_images: int, progress=None) -> Sequence:
    """Charge une séquence depuis un dossier, une archive ou une vidéo.

    `max_images` est un garde-fou : au-delà, la séquence est tronquée
    (`truncated=True`, `found` = nombre réellement trouvé, ou max+1 si inconnu).
    """
    src = Path(src)
    workdir = Path(tempfile.mkdtemp(prefix="cellulo-"))
    try:
        if src.is_dir():
            files = sorted((p for p in src.iterdir() if p.is_file() and _is_image(p.name)
                            and not p.name.startswith(".")), key=lambda p: natural_key(p.name))
            desc = f"Dossier {src.name}"
        elif is_archive(src):
            files = _extract_archive(src, workdir / "archive", max_images)
            desc = f"Archive {src.name}"
        elif src.suffix.lower() in VIDEO_EXTS:
            if not ff.available():
                raise SourceError("FFmpeg est requis pour lire une vidéo (sudo apt install ffmpeg).")
            try:
                ff.probe(src)
                files = ff.extract_frames(src, workdir / "video", fps, max_images + 1)
            except ff.FFmpegError as e:
                raise SourceError(f"Lecture de la vidéo impossible : {e}")
            desc = f"Vidéo {src.name} à {fps:g} i/s"
        else:
            raise SourceError("Choisissez un dossier, une archive ou une vidéo.")

        if not files:
            raise SourceError("Aucune image trouvée.")
        found = len(files)
        truncated = found > max_images
        files = files[:max_images]
        frames, sizes = _normalize(files, workdir / "norm")
        w, h = sizes[0]
        return Sequence(frames=frames, ratio=w / h, description=desc,
                        found=found, truncated=truncated, workdir=workdir)
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
