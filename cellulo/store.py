"""Stockage des réglages et des projets dans les dossiers XDG standard.

- réglages généraux : ``~/.config/cellulo/settings.json``
- projets (grilles de chaque page, fps…) : ``~/.local/share/cellulo/projects/<clé>.json``
  La clé est calculée à partir des fichiers d'entrée (chemin, taille, date) :
  rouvrir les mêmes scans retrouve automatiquement les grilles déjà calées.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / "cellulo"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "cellulo"


def _read(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass  # un réglage perdu ne doit jamais faire planter l'application


def load_settings() -> dict:
    return _read(config_dir() / "settings.json")


def save_settings(data: dict) -> None:
    _write(config_dir() / "settings.json", data)


def project_key(files) -> str:
    h = hashlib.sha1()
    for f in files:
        p = Path(f)
        try:
            st = p.stat()
            h.update(f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}\n".encode())
        except OSError:
            h.update(f"{p}\n".encode())
    return h.hexdigest()[:20]


def load_project(key: str) -> dict:
    return _read(data_dir() / "projects" / f"{key}.json")


def save_project(key: str, data: dict) -> None:
    _write(data_dir() / "projects" / f"{key}.json", data)
