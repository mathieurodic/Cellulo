"""Appels à FFmpeg / FFprobe (extraction d'images, encodage)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image


class FFmpegError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _run(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, check=True, capture_output=True, text=True)
    except FileNotFoundError:
        raise FFmpegError("FFmpeg est introuvable : installez-le (ex. `sudo apt install ffmpeg`).")
    except subprocess.CalledProcessError as e:
        raise FFmpegError((e.stderr or "").strip()[-800:] or "FFmpeg a échoué.")
    return r.stdout


def _num(x) -> float | None:
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _rate(s: str | None) -> float | None:
    if not s or "/" not in s:
        return _num(s)
    a, _, b = s.partition("/")
    a, b = _num(a), _num(b)
    return a / b if a and b else None


def probe(path: Path) -> dict:
    """Renvoie {width, height, fps, duration} (valeurs None si inconnues)."""
    out = _run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate,duration:format=duration",
        "-of", "json", str(path),
    ])
    d = json.loads(out or "{}")
    streams = d.get("streams") or []
    if not streams:
        raise FFmpegError("Aucune piste vidéo dans ce fichier.")
    s = streams[0]
    return {
        "width": s.get("width"),
        "height": s.get("height"),
        "fps": _rate(s.get("avg_frame_rate")),
        "duration": _num(s.get("duration")) or _num((d.get("format") or {}).get("duration")),
    }


def extract_frames(video: Path, outdir: Path, fps: float, limit: int) -> list[Path]:
    """Extrait au plus `limit` images PNG à `fps` images/s (fps <= 0 : cadence native)."""
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video)]
    if fps and fps > 0:
        cmd += ["-vf", f"fps={fps}"]
    cmd += ["-frames:v", str(limit), "-start_number", "1", str(outdir / "%06d.png")]
    _run(cmd)
    return sorted(outdir.glob("*.png"))


@lru_cache(maxsize=None)
def _has_encoder(name: str) -> bool:
    try:
        return name in _run(["ffmpeg", "-hide_banner", "-encoders"])
    except FFmpegError:
        return False


FORMATS = {
    "mp4": ("MP4 (H.264)", ".mp4"),
    "gif": ("GIF animé", ".gif"),
    "webm": ("WebM (VP9)", ".webm"),
    "png": ("Suite d'images PNG", ""),
}


def write_frames(frames: list[Image.Image], outdir: Path, pattern: str = "frame_{:04d}.png",
                 progress=None) -> list[Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, im in enumerate(frames):
        p = outdir / pattern.format(i + 1)
        im.save(p)
        paths.append(p)
        if progress:
            progress(i + 1, len(frames))
    return paths


def encode_frames(frames: list[Image.Image], out: Path, fmt: str, fps: float,
                  loop: bool = True, progress=None) -> None:
    """Encode des images PIL (toutes de même taille) en `fmt` : mp4, gif ou webm."""
    if not frames:
        raise FFmpegError("Aucune image à encoder.")
    with tempfile.TemporaryDirectory(prefix="cellulo-enc-") as tmp:
        tmpdir = Path(tmp)
        write_frames(frames, tmpdir, "{:06d}.png", progress)
        src = ["ffmpeg", "-v", "error", "-y", "-framerate", f"{fps}", "-i", str(tmpdir / "%06d.png")]
        even = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if fmt == "mp4":
            if _has_encoder("libx264"):
                codec = ["-c:v", "libx264", "-crf", "17", "-preset", "medium"]
            else:
                codec = ["-c:v", "mpeg4", "-q:v", "2"]
            cmd = src + ["-vf", even] + codec + ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
        elif fmt == "webm":
            cmd = src + ["-vf", even, "-c:v", "libvpx-vp9", "-crf", "28", "-b:v", "0",
                         "-pix_fmt", "yuv420p", str(out)]
        elif fmt == "gif":
            vf = "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse"
            cmd = src + ["-vf", vf, "-loop", "0" if loop else "-1", str(out)]
        else:
            raise FFmpegError(f"Format inconnu : {fmt}")
        _run(cmd)
