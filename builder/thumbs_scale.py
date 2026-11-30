"""Scale up the car in every (already reframed) Autoshow thumbnail, keeping its centre and ground line.

Measured 31 Oct 2026: the reframed FM4 thumbnails draw a car 1.3% smaller per metre of car length than FH1's own (78.4 vs 79.4
px/m); testers still see them as small. Each thumbnail's hero and its small side view are scaled by --scale about the same
centre x and bottom edge (fh1_thumb._place), so only the size changes.

python thumbs_scale.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--scale 1.08]
"""
from __future__ import annotations

import argparse
import io
import re
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

import fh1_thumb as ft
import veyron_panels as vp

THUMB = re.compile(r"/thumbnails/thumbnail_\d+\.tga$", re.I)


def scale_array(a: np.ndarray, k: float) -> np.ndarray:
    """One reframed thumbnail (288 x 768 RGBA): the hero and the small side view each scaled by k about their own centre and ground line."""
    assert a.shape[:2] == (288, 768), a.shape
    hero = ft._place(a[:, :608], k, ft.HERO_CX, ft.HERO_BOTTOM, (288, 608), mirror=False)
    small = np.rot90(a[:, 608:], -1)                                  # 160 x 288, upright
    small = ft._place(small, k, ft.SMALL_CX, ft.SMALL_BOTTOM, (160, 288), mirror=False)
    out = np.zeros_like(a)
    out[:, :608] = hero
    out[:, 608:] = np.rot90(small, 1)
    return out


def scale_tga(tga: bytes, k: float) -> bytes:
    out = scale_array(np.asarray(Image.open(io.BytesIO(tga)).convert("RGBA")), k)
    buf = io.BytesIO()
    Image.fromarray(out, "RGBA").save(buf, "TGA", compression="tga_rle")
    return buf.getvalue()


def main(package: Path, destination: Path, k: float):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            updates = {n: scale_tga(zf.read(n), k) for n in zf.namelist() if THUMB.search(n)}
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, len(updates), "thumbnails", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--scale", type=float, default=1.08)
    a = ap.parse_args()
    main(a.package, a.destination, a.scale)
