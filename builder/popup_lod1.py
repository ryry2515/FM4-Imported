"""Make a pop-up car's LOD1 headlight pod fit its LOD0 pod (Corvette Z06 '02: "on LOD1 the pop-up body piece is way too thick and goes into
the headlight", user, 1 Nov 2026).

FM4's LOD1 pop-up parts are a crude copy of the LOD0 ones: on the Z06 '02 the black housing has a lip hanging 9 cm under the lens and a rear
wall rising 4-5 cm above the lid, and the lens glass is 3.7 cm taller and 3 cm wider than the LOD0 lens, so it pokes out of the bezel.
FH1's chase camera shows LOD1, so it looked like a thick black block around a lamp that is too big for it.

For every side of a car where the LOD1 'up' pod is clearly off its LOD0 pod:
  * housing + lid ('black', 'body') vertices more than --snap-cm (default 0.8) from the LOD0 housing/lid surface are moved onto that
    surface (nearest point);
  * the lens ('detail_glass_clear') is fitted, axis by axis, into the bounding box of the LOD0 lens;
  * the closed 'down' section is rebuilt from the changed 'up' exactly like fm4_import does (deep copy, rotated back by the hinge recovered
    from the old pair, the down part's own buffer keys kept), so the hinge animation still lines up.
Triangles, UVs and tangent frames are untouched, only positions move. A car is only touched when something is off by more than --min-cm
(default 3 for the housing / 1.5 for the lens); a second run finds nothing to do.

python popup_lod1.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars all|CAR,CAR] [--dry]
"""
from __future__ import annotations

import argparse
import copy
import re
import zipfile
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_hinge
import popup_open
import veyron_panels as vp

SNAP = 0.008              # m: housing/lid vertices further than this from the LOD0 surface are moved onto it
HOUSING_OFF = 0.03        # m: the pod is only touched if a housing vertex is this far off the LOD0 surface ...
LENS_OFF = 0.015          # ... or the lens bounding box differs from the LOD0 lens by this much


def verts_of(sec: fc.Section, pool, name: str) -> np.ndarray:
    out = set()
    for sub in sec.subs:
        if sub.name == name and sub.lod >= 1:                           # every LOD >= 1 shares the pool
            t = vp._triangles(sub)
            out.update(int(i) for i in np.unique(t[np.all(t < pool.count, axis=1)]))
    return np.array(sorted(out), dtype=np.int64)


def surface_samples(sec: fc.Section, pool, lod: int, names, step: float = 0.004) -> np.ndarray:
    pos = cv._world(sec, pool)
    pts = []
    for sub in sec.subs:
        if sub.lod != lod or sub.name not in names:
            continue
        t = vp._triangles(sub)
        t = t[np.all(t < len(pos), axis=1)]
        for a, b, c in pos[t]:
            n = max(1, int(max(np.linalg.norm(b - a), np.linalg.norm(c - a), np.linalg.norm(c - b)) / step))
            i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1))
            keep = (i + j) <= n
            u, v = i[keep] / n, j[keep] / n
            pts.append(a + u[:, None] * (b - a) + v[:, None] * (c - a))
    return np.vstack(pts)


def lens_box(sec: fc.Section, pool, lod: int):
    pos = cv._world(sec, pool)
    pts = []
    for sub in sec.subs:
        if sub.name == "detail_glass_clear" and sub.lod == lod:
            t = vp._triangles(sub)
            pts.append(pos[np.unique(t[np.all(t < len(pos), axis=1)])])
    if not pts:
        return None
    p = np.vstack(pts)
    return p.min(0), p.max(0)


def trim(main: bytes, lod0: bytes, cockpit: bytes | None = None):
    """-> (new main bytes or the old ones, [report])"""
    m, l0 = fc.parse(main), fc.parse(lod0)
    ck = fc.parse(cockpit) if cockpit else None
    report, changed = [], False
    for side in ("L", "R"):
        up_i = next((i for i, s in enumerate(m.sections) if s.name.lower() == f"headlight{side}up".lower()), None)
        dn_i = next((i for i, s in enumerate(m.sections) if s.name.lower() == f"headlight{side}down".lower()), None)
        s0 = popup_open.section(l0, f"headlight{side}Up")
        if up_i is None or dn_i is None or s0 is None or not s0.lod0.count:
            continue
        up, down = m.sections[up_i], m.sections[dn_i]
        if not up.lod.count:
            continue
        if popup_open.state(l0, m, side, ck) == "closed":
            report.append(f"{side}: LOD0 pods are not open - run popup_open first")
            continue
        ref = surface_samples(s0, s0.lod0, 0, ("black", "body"))
        if not len(ref):
            continue
        tree = cKDTree(ref)
        pos = cv._world(up, up.lod)
        hv = np.union1d(verts_of(up, up.lod, "black"), verts_of(up, up.lod, "body"))
        lv = verts_of(up, up.lod, "detail_glass_clear")
        if not len(hv):
            continue
        d, nearest = tree.query(pos[hv])
        worst = float(d.max())
        box0, box1 = lens_box(s0, s0.lod0, 0), lens_box(up, up.lod, 1)
        lens_off = 0.0 if box0 is None or box1 is None else float(max(np.abs(box0[0] - box1[0]).max(), np.abs(box0[1] - box1[1]).max()))
        if worst < HOUSING_OFF and lens_off < LENS_OFF:
            report.append(f"{side}: LOD1 pod already fits LOD0 (housing off by {worst * 100:.1f} cm, lens {lens_off * 100:.1f} cm)")
            continue
        for other in ("oldhead", "matte_colors", "detail_glass_clear"):          # never move vertices another mesh shares
            if len(np.intersect1d(hv, verts_of(up, up.lod, other))):
                raise ValueError(f"{side}: housing/lid shares vertices with {other}")
        hinge = popup_open.hinge_from_lod1(m, side)
        if hinge is None:
            report.append(f"{side}: no exact hinge in LOD1 - left alone")
            continue
        new = pos.copy()
        far = d > SNAP
        new[hv[far]] = ref[nearest[far]]
        lens_msg = ""
        if len(lv) and box0 is not None and box1 is not None and lens_off >= 0.005:
            scale = (box0[1] - box0[0]) / np.maximum(box1[1] - box1[0], 1e-6)
            new[lv] = box0[0] + (pos[lv] - box1[0]) * scale
            # the bulb / reflector plates sit right behind the lens and were sized to the old, oversized one: same x/y fit, depth kept
            bv = np.union1d(verts_of(up, up.lod, "oldhead"), verts_of(up, up.lod, "matte_colors"))
            if len(np.intersect1d(bv, lv)):
                raise ValueError(f"{side}: lens shares vertices with the bulb")
            new[bv, :2] = box0[0][:2] + (pos[bv, :2] - box1[0][:2]) * scale[:2]
            lens_msg = f", lens + bulb plates fitted to the LOD0 lens ({lens_off * 100:.1f} cm off)"
        o = np.asarray(up.offset, np.float64)
        bmax = np.maximum(np.abs(new - o).max(0), 1e-3) * 1.0005
        v = up.lod.vertices().copy()
        v[:, :8] = cv._encode_pos(new, up.offset, bmax)
        up.lod.data = v.tobytes()
        up.bmin, up.bmax = list(-bmax), list(bmax)
        if hasattr(up, "fraw"):
            del up.fraw
        sec = copy.deepcopy(up)                                   # rebuild the closed 'down' part the way fm4_import does
        sec.name = down.name
        sec.lod.bone = down.lod.bone.copy()
        sec.lod0.bone = down.lod0.bone.copy()
        popup_hinge.rotate_section(sec, -hinge["angle_rad"], np.asarray(hinge["pivot"]), np.asarray(hinge["axis"]))
        m.sections[dn_i] = sec
        report.append(f"{side}: {int(far.sum())} of {len(hv)} housing/lid vertices moved onto the LOD0 surface (worst {worst * 100:.1f} cm){lens_msg}; closed copy rebuilt")
        changed = True
    if not changed:
        return main, report
    out = fc.build(m)
    chk = fc.parse(out)
    for side in ("L", "R"):                                       # the rebuilt pair must still be an exact hinge
        h = popup_open.hinge_from_lod1(chk, side)
        if h is None or h["rms_m"] > 0.002:
            raise ValueError(f"{side}: rebuilt down/up pair is not an exact hinge any more")
    return out, report


def main(package: Path, destination: Path | None, cars: list[str], dry: bool):
    if destination and not dry:
        if destination.exists():
            raise SystemExit(f"{destination} exists")
        destination.mkdir(parents=True)
    wanted = {c.lower() for c in cars}
    every = wanted == {"all"}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if every:
                wanted = {m.group(1) for k in names if (m := re.fullmatch(r"media/cars/([^/]+)/\1_lod0\.carbin", k))}
            for car in sorted(wanted):
                a, b = f"media/cars/{car}/{car}.carbin", f"media/cars/{car}/{car}_lod0.carbin"
                if a not in names or b not in names:
                    continue
                old = zf.read(names[a])
                if every and not re.search(rb"headlight[LR][Uu][Pp]", old):
                    continue
                ck_name = f"media/cars/{car}/{car}_cockpit.carbin"
                try:
                    new, rep = trim(old, zf.read(names[b]), zf.read(names[ck_name]) if ck_name in names else None)
                except Exception as e:                      # noqa: BLE001 - leave that car alone
                    print(car, "-> skipped:", e, flush=True)
                    continue
                if rep and (not every or any("moved" in r or "not open" in r for r in rep)):
                    print(car, "->", " | ".join(rep), flush=True)
                if new != old:
                    updates[names[a]] = new
                    s = f"media/cars/{car}/stripped_{car}.carbin"
                    if s in names:
                        updates[names[s]] = fc.build(fc.parse(new), stripped=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", default="all")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.dry)
