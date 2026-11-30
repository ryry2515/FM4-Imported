"""Veyron 16.4: give every swatch its own side-panel colour, the way FH1 does two-tone cars.

FH1 (Mini Cooper S, Challenger...) ships several pre-painted body textures (nodamage<variant>.xds +
nodamage<variant>_LOD0.xds) and Combo_Colors.BaseTexture names the one each swatch uses. The Veyron's panels are baked
red in nodamage*.xds (alpha 255 = never painted), so every swatch kept red panels although FM4 gives each swatch a second
colour (Combo_Colors_Exceptions.ColorStripe).

This copies the two textures once per swatch with the panels recoloured to that swatch's second colour (all mip
levels; blocks without panel pixels stay byte-identical), adds them to the car's archive next to the originals and points
Combo_Colors.BaseTexture at them. The model is not touched.

python veyron_swatches.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER
Output: <new>/3060_pri_99.zip-style archive + the changed merge database (both to be copied over the package's own).
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import zipfile
from pathlib import Path

import numpy as np

import fh6_to_fh1 as f6
import veyron_panels as vp
from fh1_port_textures import xds_info

CAR = "BUG_Veyron_09"
BADGE_ROWS = 230          # atlas rows (at 2048) holding the red Bugatti oval badge: never recoloured


def recolour_texture(data: bytes, target: tuple[int, int, int]) -> tuple[bytes, dict]:
    info = xds_info(data)
    assert info["fmt"] in (20, 53) and info["endian"] == 1, info
    w, h = info["w"], info["h"]
    buf = bytearray(data)
    stats = {"levels": 0, "blocks": 0}
    tgt = np.array(target, np.float32)
    for lvl, (off, lw, lh, aw, ah) in enumerate(vp._level_layout(w, h, len(data))):
        img = vp.xv_level(buf, off, lw, lh, aw, ah).astype(np.int32)
        r, g, b, a = img[:, :, 0], img[:, :, 1], img[:, :, 2], img[:, :, 3]
        red = (a > 0) & (r > 2 * g + 8) & (r > 24) & (r > 2 * b + 8)
        red[: BADGE_ROWS * lw // 2048] = False
        if not red.any():
            continue
        bw, bh = lw // 4, lh // 4
        cover = red.reshape(bh, 4, bw, 4).sum(axis=(1, 3))
        n = aw * ah * 16
        raw = np.frombuffer(bytes(buf[off:off + n]), np.uint8).reshape(-1, 2)[:, ::-1].reshape(-1, 16).copy()
        yy, xx = np.mgrid[0:bh, 0:bw].astype(np.int64)
        addr = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 16).reshape(bh, bw)
        new = img.copy()
        scale = np.clip(r / 131.0, 0.0, 1.6)                       # the baked red is a flat ~131
        for c in range(3):
            new[:, :, c] = np.where(red, np.clip(tgt[c] * scale, 0, 255), img[:, :, c])
        new = new.astype(np.uint8)
        for by, bx in zip(*np.nonzero(cover)):
            blk = new[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4]
            raw[addr[by, bx]] = np.frombuffer(vp._encode_block(blk), np.uint8)
        buf[off:off + n] = raw.reshape(-1, 2)[:, ::-1].reshape(-1).tobytes()
        stats["levels"] += 1
        stats["blocks"] += int((cover > 0).sum())
    return bytes(buf), stats


def build(package: Path, destination: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    dz = package / "Media/DLCZips"
    prefix = f"media/cars/{CAR}/"
    dbfile = next(dz.glob("*_pri_99/Media/db/patch/*.slt"))
    db = sqlite3.connect(dbfile)
    row = db.execute("select Id from Data_Car where MediaName=? collate nocase", (CAR,)).fetchone()
    if row is None:                       # the v3 pack is split into several packages; only one of them holds this car
        db.close()
        print(f"{CAR} is not in this package - nothing to do", flush=True)
        return
    car_id = row[0]
    swatches = db.execute("select Sequence, ColorStripe from Combo_Colors_Exceptions where Ordinal=? and HasStripe=1 order by Sequence",
                          (car_id,)).fetchall()
    db.close()
    print(f"{CAR} id {car_id}: {len(swatches)} swatches with a second colour", flush=True)
    destination.mkdir(parents=True)
    for path in sorted(dz.glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            big_name, small_name = names.get(prefix.lower() + "nodamage_lod0.xds"), names.get(prefix.lower() + "nodamage.xds")
            if not big_name:
                continue
            if f"{prefix.lower()}nodamagepanel1.xds" in names:
                print("Veyron swatch textures are already in this package: nothing to do", flush=True)
                shutil.rmtree(destination)
                return
            big, small = zf.read(big_name), zf.read(small_name)
            extra = {}
            for seq, stripe in swatches:
                rgb = ((stripe >> 16) & 255, (stripe >> 8) & 255, stripe & 255)
                nb, s1 = recolour_texture(big, rgb)
                ns, s2 = recolour_texture(small, rgb)
                extra[f"media/cars/{CAR}/nodamagepanel{seq}_LOD0.xds"] = (big_name, nb)
                extra[f"media/cars/{CAR}/nodamagepanel{seq}.xds"] = (small_name, ns)
                print(f"  swatch {seq}: second colour #{stripe:06X}  2048 {s1}  1024 {s2}", flush=True)
        vp.write_archive(path, destination / path.name, {}, extra)
        print("written", destination / path.name, flush=True)
        break
    else:
        raise SystemExit("Veyron archive not found")
    # database: point each swatch at its texture
    out_db = destination / dbfile.name
    shutil.copy2(dbfile, out_db)
    con = sqlite3.connect(out_db)
    n = 0
    for seq, _ in swatches:
        n += con.execute("update Combo_Colors set BaseTexture=? where Ordinal=? and Sequence=?",
                         (f"nodamagepanel{seq}.tga", car_id, seq)).rowcount
    con.commit()
    print("Combo_Colors rows pointed at their own texture:", n, con.execute("pragma integrity_check").fetchone(), flush=True)
    con.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    a = ap.parse_args()
    build(a.package, a.destination)
