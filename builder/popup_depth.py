"""Shorten the pop-up pod behind its lens in the _lod0 file (photo mode / menus: the pods are always open there).
Corvette Z06 '02: lens 6.6 cm deep, pod 33 cm deep -> from the photo-mode camera the long lid reads as a thick block over the lens.
Vertices more than KEEP behind the lens back are compressed towards it by FACTOR (positions only; triangles, UVs, keys untouched).
Only the _lod0 file changes; the main model / cockpit (driving, closed pods) are left alone.
python popup_depth.py PACKAGE NEW_OUTPUT --cars che_corvettez06_02 [--factor 0.25] [--dry]
"""
from __future__ import annotations
import argparse, zipfile
from pathlib import Path
import numpy as np
import fh1_carbin as fc, fm4_to_fh1 as cv, veyron_panels as vp, popup_open, popup_thin as pt

KEEP = 0.012


def squash(sec, factor):
    pool = sec.lod0
    pos = cv._world(sec, pool)
    lens = pt.verts(sec, pool, (0,), ("detail_glass_clear",))
    zl = pos[lens, 2]
    front_neg = pos[:, 2].mean() < 0                           # this car faces -z
    back = zl.max() if front_neg else zl.min()                 # lens back
    cut = back + KEEP if front_neg else back - KEEP
    new = pos.copy()
    beyond = (pos[:, 2] > cut) if front_neg else (pos[:, 2] < cut)
    new[beyond, 2] = cut + factor * (pos[beyond, 2] - cut)
    pt.reencode(sec, pool, new)
    return int(beyond.sum()), float(np.ptp(pos[:, 2]) * 100), float(np.ptp(new[:, 2]) * 100)


def main(package, dest, cars, factor, dry):
    if not dry:
        dest.mkdir(parents=True)
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        up = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for car in cars:
                k = f"media/cars/{car}/{car}_lod0.carbin"
                if k not in names:
                    continue
                l0 = fc.parse(zf.read(names[k]))
                for side in "LR":
                    s = popup_open.section(l0, f"headlight{side}Up")
                    n, d0, d1 = squash(s, factor)
                    print(f"{car} {side}: {n} vertices compressed, pod depth {d0:.1f} -> {d1:.1f} cm", flush=True)
                b = fc.build(l0); fc.parse(b)
                up[names[k]] = b
                st = f"media/cars/{car}/stripped_{car}_lod0.carbin"
                if st in names:
                    up[names[st]] = fc.build(fc.parse(b), stripped=True)
        if up and not dry:
            vp.write_archive(path, dest / path.name, up, None); print("written", path.name, len(up), "members")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("package", type=Path); ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True); ap.add_argument("--factor", type=float, default=0.25); ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.factor, a.dry)
