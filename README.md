# Cellulo

Aller-retour entre une animation et un damier imprimable : on imprime les images d'une
animation sur des feuilles, on colorie / peint à la main, on rescanne, et Cellulo reconstitue
l'animation.

## Installation (Linux)

```bash
sudo apt install ffmpeg            # nécessaire pour les vidéos et l'export
pip install .                      # ou : pip install PySide6-Essentials PyMuPDF Pillow
cellulo                            # ou : python -m cellulo
```

## Séquence → damier

1. Choisir un dossier d'images (tri alphabétique « naturel » : `img2` avant `img10`),
   une archive (zip, tar, tar.gz…) ou une vidéo.
2. Régler la grille (colonnes × lignes), sa couleur, les numéros, la page ; l'aperçu est en direct.
3. « Générer le PDF… » : le PDF s'ouvre une fois écrit.

Pour une vidéo, « Extraction vidéo » fixe les images/s extraites ; « Images max. » est un garde-fou
(la séquence est tronquée au-delà, avec un avertissement).

Les cases sont numérotées de gauche à droite puis de haut en bas, page après page. Le numéro est en
police à chasse fixe, dans le coin supérieur gauche de la case, de la couleur de la grille. Un pied de
page discret rappelle `colonnes×lignes` et le **ratio** des cases (à ressaisir au rescan).

## Damier scanné → animation

1. **Fichiers** : colonnes × lignes, ratio des cases (L/H), puis un ou plusieurs PDF / images, dans
   l'ordre des pages. Un PDF n'est accepté que si **chaque page contient une seule image et rien
   d'autre** (pas de texte, de tracé vectoriel ni d'annotation) ; l'image est extraite telle quelle.
2. **Calage** page par page (affichage noir et blanc, grille rouge) :
   - glisser = déplacer · clic droit + glisser = pivoter · molette = zoom fin (Maj = plus rapide)
   - Ctrl+molette = zoom de la vue · clic milieu = déplacer la vue
   - flèches = 1 px (Maj : 10 px) · Ctrl+←/→ = rotation fine · Ctrl+↑/↓ = zoom fin
   - ⟲ / ⟳ 90° si la page est scannée de travers ; « Copier la grille de la page précédente »
   - « Images au total » ignore les cases vides de la dernière page (teintées en rouge)
   - « Marge intérieure » rogne l'intérieur de chaque case pour exclure les traits (pointillés orange)
3. **Aperçu** : lecture ou image par image, cadence réglable, puis export MP4, GIF, WebM ou suite
   de PNG (via FFmpeg).

Les grilles de chaque page, la cadence, etc. sont enregistrées automatiquement et retrouvées si l'on
rouvre les mêmes fichiers :

- réglages : `~/.config/cellulo/settings.json`
- projets : `~/.local/share/cellulo/projects/*.json`

## Tests

```bash
python tests/test_roundtrip.py     # cœur, sans interface : PDF → faux scans → images
python tests/test_gui_smoke.py     # interface hors écran, souris simulée, captures d'écran
```

## Architecture

```
cellulo/sources.py    dossier / archive / vidéo -> liste d'images
cellulo/sheet.py      images -> PDF en damier (PyMuPDF) + aperçu
cellulo/extract.py    scans -> cases redressées (géométrie de la grille, validation des PDF)
cellulo/ffmpeg.py     extraction d'images et encodage
cellulo/store.py      réglages et projets (dossiers XDG)
cellulo/gui/          interface PySide6
```
