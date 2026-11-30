"""Ship every car thumbnail as FH1's native .xds as well as the .tga (Autoshow brand-page lag test).

Every FH1 car and every official DLC car uses Thumbnail_<id>.xds: 768x288 uncompressed 32-bit, tiled, 884,788 bytes, which
the game can use as it is. FM4 Imported ships RLE .tga files, which the brand page has to decode for every car of the brand
each time it opens. This adds Thumbnail_<id>.xds next to each .tga (the .tga stays, because a car already in a save keeps
the .tga path in its garage row) and points Data_Car.Thumbnail at the .xds. Every image is decoded back and compared.

python thumbs_to_xds.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --fh1-game <FH1 game folder>
Output: the changed archives plus the changed merge database (copy both over the package's own).
"""
from __future__ import annotations

import argparse
import io
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

import fh1_sources as src
import fh1_thumb
import veyron_panels as vp

THUMB = re.compile(r"^(.*/thumbnails/thumbnail_(\d+))\.tga$", re.I)


def main(package: Path, destination: Path, fh1_game: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    template = src.zread(src.open_fh1_game(fh1_game).ui_textures, "Thumbnails/Thumbnail_1006.xds")
    assert len(template) == 884788, len(template)
    dz = package / "Media/DLCZips"
    dbfile = next(dz.glob("*_pri_99/Media/db/patch/*.slt"))
    destination.mkdir(parents=True)
    done, odd = [], []
    for path in sorted(dz.glob("*.zip")):
        extra = {}
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                m = THUMB.match(n)
                if not m:
                    continue
                rgba = np.asarray(Image.open(io.BytesIO(zf.read(n))).convert("RGBA"))
                if rgba.shape[:2] != (288, 768):
                    odd.append((n, rgba.shape))
                    continue
                xds = fh1_thumb.encode_xds_like(template, rgba)
                assert np.array_equal(fh1_thumb.decode_xds_like(xds), rgba), n
                extra[m.group(1) + ".xds"] = (n, xds)
                done.append(int(m.group(2)))
        if extra:
            vp.write_archive(path, destination / path.name, {}, extra)
            print("written", path.name, len(extra), "thumbnails", flush=True)
    out_db = destination / dbfile.name
    shutil.copy2(dbfile, out_db)
    con = sqlite3.connect(out_db)
    n = 0
    for tid in done:
        n += con.execute("update Data_Car set Thumbnail=replace(Thumbnail, ?, ?) where Thumbnail like ?",
                         (f"Thumbnail_{tid}.tga", f"Thumbnail_{tid}.xds", f"%Thumbnail_{tid}.tga")).rowcount
    con.commit()
    print("Data_Car rows pointed at .xds:", n, "of", len(done), con.execute("pragma integrity_check").fetchone(), flush=True)
    con.close()
    if odd:
        print("not converted (unexpected size):", odd)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--fh1-game", type=Path, required=True)
    a = ap.parse_args()
    main(a.package, a.destination, a.fh1_game)
