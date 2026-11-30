"""Measure how a pop-up car's closed headlight lids sit against the bodywork. Numbers only, no game files are written.

    python popup_measure.py CAR_PACKAGE_FOLDER_OR_ZIP CAR_MEDIANAME

CAR_PACKAGE_FOLDER_OR_ZIP: a per-car cache folder (<out>/car_cache/<Car>/pkg), a package folder holding Media/DLCZips, or one of its zips.
Prints, for the left lid:
  planes   pitch / roll / height of the lid's top plane in each model file (photo mode = LOD0 pods in the _lod0 and _cockpit files, driving =
           LOD1 'down' lid in the main file). The files should agree: a lid that differs between them shows as two lids.
  driving  lid height minus the surrounding hood / bumper rim, per side (front, back, outer, inner), in mm. Positive = the lid is higher.
  photo    how far the hood's front lip stands above the lid's back edge (mm). A lid recessed behind a high lip casts a shadow band.

All three are MEASURED from the vertex data (a top-down height map of the paint surfaces). What they mean in game is a guess until seen.
Used on the Supra '92, RX-7 '90 and Corvette Z06 '02 (see docs/POPUP_LIDS_HANDOFF.md).
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_open as po
import popup_pods as pp
import veyron_panels as vp

RES = 0.004
X0, X1, Z0, Z1 = -1.0, 0.0, -2.4, -1.2
NX, NZ = int((X1 - X0) / RES), int((Z1 - Z0) / RES)


def open_car(path: Path, car: str):
    """-> {suffix: parsed carbin} for '', '_lod0', '_cockpit'."""
    zips = [path] if path.suffix.lower() == ".zip" else sorted(path.glob("Media/DLCZips/*.zip")) + sorted(path.glob("pkg/Media/DLCZips/*.zip"))
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if f"media/cars/{car.lower()}/{car.lower()}.carbin" in names:
                return {s: fc.parse(zf.read(names[f"media/cars/{car.lower()}/{car.lower()}{s}.carbin"]))
                        for s in ("", "_lod0", "_cockpit") if f"media/cars/{car.lower()}/{car.lower()}{s}.carbin" in names}
    raise SystemExit(f"{car} not found in {path}")


def raster(carbin, pool_attr: str, lod: int, pick, subname: str | None = None) -> np.ndarray:
    """Top-down height map (max y per cell) of the sub-meshes the draw lists really draw."""
    _, arrays, _ = cv.draw_lists(carbin.header)
    drawn = {(e >> 16, e & 0xFFFF) for a in arrays for e in a}
    H = np.full((NZ, NX), -9.0)
    for si, sec in enumerate(carbin.sections):
        pool = getattr(sec, pool_attr)
        if not pick(sec.name) or not pool.count:
            continue
        pos = cv._world(sec, pool)
        for subi, sub in enumerate(sec.subs):
            if sub.lod != lod or (si, subi) not in drawn or (subname and sub.name != subname):
                continue
            t = vp._triangles(sub)
            for tri in pos[t[np.all(t < len(pos), axis=1)]]:
                a, b, c = tri[:, [0, 2]]
                lo = np.maximum(np.floor((np.min([a, b, c], 0) - [X0, Z0]) / RES).astype(int), 0)
                hi = np.minimum(np.ceil((np.max([a, b, c], 0) - [X0, Z0]) / RES).astype(int), [NX - 1, NZ - 1])
                if hi[0] < lo[0] or hi[1] < lo[1]:
                    continue
                gx, gz = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
                px, pz = X0 + (gx + .5) * RES, Z0 + (gz + .5) * RES
                d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
                if abs(d) < 1e-12:
                    continue
                l1 = ((b[1] - c[1]) * (px - c[0]) + (c[0] - b[0]) * (pz - c[1])) / d
                l2 = ((c[1] - a[1]) * (px - c[0]) + (a[0] - c[0]) * (pz - c[1])) / d
                ins = (l1 >= -1e-6) & (l2 >= -1e-6) & (1 - l1 - l2 >= -1e-6)
                y = l1 * tri[0, 1] + l2 * tri[1, 1] + (1 - l1 - l2) * tri[2, 1]
                H[gz[ins], gx[ins]] = np.maximum(H[gz[ins], gx[ins]], y[ins])
    return H


def plane_line(label, sec, pool, lod):
    tp = pp.top_plane(sec, pool, lod)
    if tp is None:
        return f"{label}: no top face"
    c, _, zm = tp
    return f"{label}: height {c[0]:.3f} m at z {zm:+.3f}, pitch {np.degrees(np.arctan(c[2])):+.1f} deg, roll {np.degrees(np.arctan(c[1])):+.1f} deg"


def main(path: Path, car: str):
    f = open_car(path, car)
    m, l0, ck = f[""], f.get("_lod0"), f.get("_cockpit")
    print(f"== {car}: files {sorted(k or 'main' for k in f)}")
    print("planes (left lid):")
    dn = next(s for s in m.sections if s.name.lower() == "headlightldown")
    print("  " + plane_line("driving   LOD1 down (main)   ", dn, dn.lod, 1))
    if l0 is not None and po.section(l0, "headlightLUp") is not None:
        up = po.section(l0, "headlightLUp")
        print("  " + plane_line("photo     LOD0 up (_lod0)    ", up, up.lod0, 0))
    if ck is not None and any(s.name.lower() == "headlightldown" for s in ck.sections):
        cd = next(s for s in ck.sections if s.name.lower() == "headlightldown")
        print("  " + plane_line("photo     LOD0 down (cockpit)", cd, cd.lod0, 0))
    # driving: lid vs the surrounding rim
    isbody = lambda n: not re.search(r"headlight|wheel|tire|glass|brake|caliper|undercarriage|interior|cockpit|shadow|light", n, re.I)
    H = raster(m, "lod", 1, isbody)
    Hp = raster(m, "lod", 1, lambda n: n.lower() == "headlightldown")
    pod = Hp > -8
    if pod.any():
        ring = ndimage.binary_dilation(pod, iterations=12) & ~ndimage.binary_dilation(pod, iterations=3) & (H > -8)
        _, idx = ndimage.distance_transform_edt(~pod, return_indices=True)
        near = Hp[idx[0], idx[1]]
        ring &= np.abs(near - H) < 0.08
        zz, xx = np.nonzero(ring)
        zc, xc = np.nonzero(pod)
        d = (near - H)
        out = []
        for name, sel in (("front", zz < zc.mean() - 8), ("back", zz > zc.mean() + 8), ("outer", xx < xc.mean() - 8), ("inner", xx > xc.mean() + 8)):
            if sel.any():
                out.append(f"{name} {np.median(d[zz[sel], xx[sel]]) * 1000:+.0f}")
        print(f"driving: lid minus hood/bumper rim, mm (positive = lid higher): median {np.median(d[ring]) * 1000:+.0f} | " + "  ".join(out))
    # photo: hood lip behind the lid
    if ck is not None and any(s.name.lower() == "headlightldown" for s in ck.sections):
        lid = raster(ck, "lod0", 0, lambda n: n.lower() == "headlightldown", "body")
        parts = []
        if l0 is not None:
            parts.append(raster(l0, "lod0", 0, lambda n: n.lower() == "body"))
        parts.append(raster(ck, "lod0", 0, lambda n: n.lower().startswith("hood")))
        hood = np.maximum.reduce(parts)
        pod = lid > -8
        print("photo: hood lip above the lid's back edge, mm (a high lip shadows the back of the lid):")
        for xc in np.arange(-0.80, -0.44, 0.06):
            col = int((xc - X0) / RES)
            zs = np.nonzero(pod[:, col])[0]
            if not len(zs):
                continue
            behind = hood[zs.max() + 1:zs.max() + 8, col]
            behind = behind[behind > -8]
            if len(behind):
                print(f"  x {xc:+.2f}: {1000 * (behind.max() - lid[zs.max(), col]):+4.0f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("car")
    a = ap.parse_args()
    main(a.package, a.car)
