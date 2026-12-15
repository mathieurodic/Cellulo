"""Reading an image sequence: folder, archive or video."""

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
MAX_MEMBER_BYTES = 500 * 1024 * 1024  # guard against booby-trapped archives

Image.MAX_IMAGE_PIXELS = 400_000_000  # high-resolution scans


class SourceError(Exception):
    pass


def natural_key(s: str):
    """Natural alphabetical sort: image2 comes before image10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def is_archive(p: Path) -> bool:
    n = p.name.lower()
    return p.suffix.lower() in ZIP_EXTS or n.endswith(TAR_SUFFIXES)


@dataclass
class Sequence:
    frames: list[Path]
    ratio: float                      # width / height of the first image
    description: str
    found: int = 0                    # number of images found before truncation
    truncated: bool = False
    workdir: Path | None = field(default=None, repr=False)

    def cleanup(self) -> None:
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.workdir = None


def _is_image(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXTS


def _extract_archive(path: Path, dest: Path, limit: int) -> list[Path]:
    """Write the first `limit`+1 images (natural order) flat into dest.

    Original names are only used for sorting: only numbered files are written,
    so nothing can ever escape the destination folder.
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
                        raise SourceError(f"File too large in the archive: {info.filename}")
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
                        raise SourceError(f"File too large in the archive: {m.name}")
                    p = dest / f"{n:06d}{Path(m.name).suffix.lower()}"
                    f = tf.extractfile(m)
                    if f is None:
                        continue
                    with f, open(p, "wb") as dst:
                        shutil.copyfileobj(f, dst)
                    out.append(p)
        else:
            raise SourceError("Unreadable archive (supported: zip, tar, tar.gz, tar.bz2, tar.xz).")
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as e:
        raise SourceError(f"Unreadable archive: {e}")
    return out


def _normalize(files: list[Path], outdir: Path) -> tuple[list[Path], list[tuple[int, int]]]:
    """Make sure files are correctly oriented PNG/JPEG; also return their sizes."""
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
            raise SourceError(f"Unreadable image: {p.name} ({e})")
    return result, sizes


def load_sequence(src: Path, fps: float, max_images: int, progress=None) -> Sequence:
    """Load a sequence from a folder, an archive or a video.

    `max_images` is a safety net: beyond it the sequence is truncated
    (`truncated=True`; `found` = number actually found, or max+1 if unknown).
    """
    src = Path(src)
    workdir = Path(tempfile.mkdtemp(prefix="cellulo-"))
    try:
        if src.is_dir():
            files = sorted((p for p in src.iterdir() if p.is_file() and _is_image(p.name)
                            and not p.name.startswith(".")), key=lambda p: natural_key(p.name))
            desc = f"Folder {src.name}"
        elif is_archive(src):
            files = _extract_archive(src, workdir / "archive", max_images)
            desc = f"Archive {src.name}"
        elif src.suffix.lower() in VIDEO_EXTS:
            if not ff.available():
                raise SourceError("FFmpeg is required to read a video (sudo apt install ffmpeg).")
            try:
                ff.probe(src)
                files = ff.extract_frames(src, workdir / "video", fps, max_images + 1)
            except ff.FFmpegError as e:
                raise SourceError(f"Cannot read the video: {e}")
            desc = f"Video {src.name} at {fps:g} fps"
        else:
            raise SourceError("Choose a folder, an archive or a video.")

        if not files:
            raise SourceError("No image found.")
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
