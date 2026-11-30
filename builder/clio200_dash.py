"""Renault Clio 200 Cup '10 (REN_Clio200Cup_10): free-roam dash showed a grey/black vent pattern and the windows picked up dark atlas texels.

Tester, 28 Nov 2026 ("fixed"): in the main carbin the `interior` section's `interior` sub-meshes (LOD1+) point at a flat dark texel of the
car's nodamage atlas, and the `window` sub-meshes of the glass sections that sample a dark/opaque or patchy area point at a clear texel.
(The user drives the 200 Cup, not the 197: REN_Clio197_07 does not need this.)

    python clio200_dash.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars REN_Clio200Cup_10]
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import carbin_geom as cg
import fh1_carbin as fc
import veyron_panels as vp
import xds


def dark_texel(atlas):
    """(x, y) of the first flat, opaque, dark 5x5 block (brightness 12..28) of the atlas, or None."""
    H, W = atlas.shape[:2]
    for y in range(2, H - 2, 3):
        row = atlas[y - 2:y + 3]
        for x in range(2, W - 2, 3):
            b = row[:, x - 2:x + 3]
            if b[:, :, 3].min() >= 250 and np.ptp(b[:, :, :3]) <= 3 and 12 <= b[:, :, :3].mean() <= 28:
                return x, y
    return None


def clear_texel(atlas):
    """(x, y) of the first fully transparent, bright 5x5 block, or None."""
    H, W = atlas.shape[:2]
    for y in range(2, H - 2, 3):
        for x in range(2, W - 2, 3):
            b = atlas[y - 2:y + 3, x - 2:x + 3]
            if b[:, :, 3].max() <= 6 and b[:, :, :3].min() >= 235:
                return x, y
    return None


def process(zf, names, car: str):
    main = f"media/cars/{car}/{car}.carbin"
    atlas_name = names.get(f"media/cars/{car}/nodamage.xds".lower())
    if main.lower() not in names or not atlas_name:
        return None, "no main carbin / nodamage.xds"
    atlas = xds.decode(zf.read(atlas_name)).astype(float)
    H, W = atlas.shape[:2]
    dk, cl = dark_texel(atlas), clear_texel(atlas)
    if dk is None or cl is None:
        return None, "no flat dark / clear texel in the atlas"
    ud, vd = (dk[0] + 0.5) / W, (dk[1] + 0.5) / H
    uc, vc = (cl[0] + 0.5) / W, (cl[1] + 0.5) / H
    c = fc.parse(zf.read(names[main.lower()]))
    dark = 0
    for s in c.sections:
        if s.name.lower() != "interior":
            continue
        for x in s.subs:
            if x.name == "interior" and x.lod >= 1:
                x.uvxf = [ud, 0.0, vd, 0.0] + list(x.uvxf[4:])
                dark += 1
    glass = 0
    for s in c.sections:
        if not s.lod.count or not (s.name.lower().startswith("glass") or s.name.lower() in ("body", "trunk")):
            continue
        d = cg.decode_pool(s, s.lod)
        for x in s.subs:
            if x.lod < 1 or cg.is_swatch(x) or x.name.lower() != "window":
                continue
            ids = np.unique(cg.sub_triangles(x, s.lod.count))
            if len(ids) < 4:
                continue
            uvs = cg.final_uv(d.uv0[ids], x.uvxf[:4])
            px = atlas[np.clip((uvs[:, 1] * H).astype(int), 0, H - 1), np.clip((uvs[:, 0] * W).astype(int), 0, W - 1)]
            dark_opaque = ((px[:, 3] > 60) & (px[:, :3].mean(1) < 120)).mean()
            if dark_opaque > 0.08 or px[:, :3].std() > 40:
                x.uvxf = [uc, 0.0, vc, 0.0] + list(x.uvxf[4:])
                glass += 1
    if not dark:
        return None, "no interior sub-meshes found"
    data = fc.build(c)
    back = fc.parse(data)
    updates = {names[main.lower()]: data}
    st = f"media/cars/{car}/stripped_{car.lower()}.carbin"
    if st in names:
        updates[names[st]] = fc.build(back, stripped=True)
    return updates, f"{dark} interior sub-meshes made dark, {glass} window sub-meshes made clear"


def main(package: Path, dest: Path, cars: list[str]):
    dest.mkdir(parents=True, exist_ok=True)
    wanted = {c.lower() for c in cars}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if not mm or mm.group(1) not in wanted:
                    continue
                up, rep = process(zf, names, [n for n in zf.namelist() if n.lower() == k][0].split("/")[2])
                print(f"{mm.group(1):28} {rep}", flush=True)
                if up:
                    updates.update(up)
        if updates:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", default="REN_Clio200Cup_10")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c])
