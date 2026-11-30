"""Thin the lid / visor above a pop-up headlight lens (Corvette Z06 '02: "the headlights' top bit is too thick", user, 1 Nov 2026).

FM4's open pod has a lid and a black bezel whose top bar rise 4-6 cm above the lens (Z06 '02: the lens top is y 0.539, the lid front reaches
0.596 and the bezel 0.576), so from the front and in photo mode the pod looks like a thick slab sitting on a small lens, and the bezel's
corners pinch into the lens volume.

For every side, in EVERY file that carries the pod: the LOD0 file's 'up' section, the main model's 'up' section (then the closed 'down' copy is rebuilt
from it exactly like fm4_import does) and the cockpit's closed lids (rebuilt from the LOD0 'up' pod, rotated back by the hinge), vertices of the lid
materials (body, black, misc) above the lens top are pulled down to KEEP of their height over it, and any lid vertex inside the lens volume is pushed
out through the nearest face. Only positions move (triangles, UVs, frames, keys unchanged). A pod is touched only while its lid still rises more
than 3 cm above the lens (a second run finds nothing to do).

python popup_thin.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars che_corvettez06_02 [--keep 0.4] [--dry]
"""
from __future__ import annotations

import argparse
import copy
import zipfile
from pathlib import Path

import numpy as np

import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_hinge
import popup_open
import veyron_panels as vp

LID = ("body", "black", "misc")
MIN_OVERHANG = 0.03


def verts(sec: fc.Section, pool, lods, names) -> np.ndarray:
    out = set()
    for sub in sec.subs:
        if sub.name in names and sub.lod in lods:
            t = vp._triangles(sub)
            out.update(int(i) for i in np.unique(t[np.all(t < pool.count, axis=1)]))
    return np.array(sorted(out), dtype=np.int64)


def pool_of(sec: fc.Section, lod0: bool):
    return (sec.lod0, (0,)) if lod0 else (sec.lod, (1, 2, 3, 4, 5))


def lens_extent(sec: fc.Section, lod0: bool):
    pool, lods = pool_of(sec, lod0)
    lv = verts(sec, pool, lods, ("detail_glass_clear",))
    p = cv._world(sec, pool)[lv]
    return p.min(0), p.max(0)


def overhang(sec: fc.Section, lod0: bool, y_top: float) -> float:
    pool, lods = pool_of(sec, lod0)
    lid = verts(sec, pool, lods, LID)
    return float(cv._world(sec, pool)[lid][:, 1].max() - y_top)


def reencode(sec: fc.Section, pool, new: np.ndarray) -> None:
    o = np.asarray(sec.offset, np.float64)
    bmax = np.maximum(np.abs(new - o).max(0), 1e-3) * 1.0005
    v = pool.vertices().copy()
    v[:, :8] = cv._encode_pos(new, sec.offset, bmax)
    pool.data = v.tobytes()
    sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw


def thin(sec: fc.Section, lod0: bool, y_top: float, keep: float) -> tuple[int, int]:
    """-> (vertices pulled down, vertices pushed out of the lens)"""
    pool, lods = pool_of(sec, lod0)
    pos = cv._world(sec, pool)
    lid = verts(sec, pool, lods, LID)
    for other in ("oldhead", "matte_colors", "glass", "detail_glass_clear"):
        if len(np.intersect1d(lid, verts(sec, pool, lods, (other,)))):
            raise ValueError(f"{sec.name}: lid shares vertices with {other}")
    new = pos.copy()
    up = lid[pos[lid, 1] > y_top]
    new[up, 1] = y_top + keep * (pos[up, 1] - y_top)
    lo, hi = lens_extent(sec, lod0)
    lo, hi = lo + 0.003, hi - 0.003                                     # strictly inside the lens volume
    inside = lid[np.all((new[lid] > lo) & (new[lid] < hi), axis=1)]
    for i in inside:                                                    # out through the face that needs the smallest move
        p = new[i]
        d = np.concatenate([p - lo, hi - p])
        k = int(np.argmin(d))
        axis, sign = k % 3, (-1 if k < 3 else 1)
        new[i, axis] = (lo[axis] - 0.001) if sign < 0 else (hi[axis] + 0.001)
    reencode(sec, pool, new)
    return int(len(up)), int(len(inside))


FORCE = False


def run(main: bytes, lod0: bytes, cockpit: bytes | None, keep: float):
    """-> (main, lod0, cockpit bytes, [report]); inputs are returned unchanged when nothing needed doing"""
    m, l0 = fc.parse(main), fc.parse(lod0)
    ck = fc.parse(cockpit) if cockpit else None
    report, changed = [], False
    for side in ("L", "R"):
        s0 = popup_open.section(l0, f"headlight{side}Up")
        up_i = next((i for i, s in enumerate(m.sections) if s.name.lower() == f"headlight{side}up".lower()), None)
        dn_i = next((i for i, s in enumerate(m.sections) if s.name.lower() == f"headlight{side}down".lower()), None)
        if s0 is None or not s0.lod0.count or up_i is None or dn_i is None:
            continue
        if popup_open.state(l0, m, side, ck) == "closed":
            report.append(f"{side}: LOD0 pods are not open - run popup_open first")
            continue
        lo0, hi0 = lens_extent(s0, True)
        before = overhang(s0, True, hi0[1])
        if before < MIN_OVERHANG and not (FORCE and before > 0.002):
            report.append(f"{side}: lid already within {MIN_OVERHANG * 100:.0f} cm of the lens top ({before * 100:.1f} cm)")
            continue
        hinge = popup_open.hinge_from_lod1(m, side)
        if hinge is None:
            report.append(f"{side}: no exact hinge in LOD1 - left alone")
            continue
        up, down = m.sections[up_i], m.sections[dn_i]
        a0, b0 = thin(s0, True, hi0[1], keep)
        a1, b1 = thin(up, False, hi0[1], keep)
        sec = copy.deepcopy(up)                                        # closed 'down' copy, as fm4_import builds it
        sec.name = down.name
        sec.lod.bone, sec.lod0.bone = down.lod.bone.copy(), down.lod0.bone.copy()
        popup_hinge.rotate_section(sec, -hinge["angle_rad"], np.asarray(hinge["pivot"]), np.asarray(hinge["axis"]))
        m.sections[dn_i] = sec
        if ck is not None:
            ci = next((i for i, s in enumerate(ck.sections) if s.name.lower() == f"headlight{side}down".lower()), None)
            if ci is not None and ck.sections[ci].lod0.count == s0.lod0.count:
                lid = copy.deepcopy(s0)
                lid.name = ck.sections[ci].name
                lid.lod0.bone, lid.lod.bone = ck.sections[ci].lod0.bone.copy(), ck.sections[ci].lod.bone.copy()
                popup_hinge.rotate_section(lid, -hinge["angle_rad"], np.asarray(hinge["pivot"]), np.asarray(hinge["axis"]))
                ck.sections[ci] = lid
        after = overhang(s0, True, hi0[1])
        report.append(f"{side}: lid rose {before * 100:.1f} cm over the lens, now {after * 100:.1f} cm; LOD0 {a0} pulled down / {b0} pushed out of the lens, "
                      f"LOD1 {a1} / {b1}; closed copy and cockpit lid rebuilt")
        changed = True
    if not changed:
        return main, lod0, cockpit, report
    outs = []
    for car in (m, l0) + ((ck,) if ck is not None else ()):
        b = fc.build(car)
        fc.parse(b)
        outs.append(b)
    chk = fc.parse(outs[0])
    for side in ("L", "R"):
        h = popup_open.hinge_from_lod1(chk, side)
        if h is None or h["rms_m"] > 0.002:
            raise ValueError(f"{side}: rebuilt down/up pair is not an exact hinge any more")
    return outs[0], outs[1], (outs[2] if ck is not None else cockpit), report


def main(package: Path, destination: Path | None, cars: list[str], keep: float, dry: bool):
    if destination and not dry:
        if destination.exists():
            raise SystemExit(f"{destination} exists")
        destination.mkdir(parents=True)
    wanted = {c.lower() for c in cars}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for car in sorted(wanted):
                keys = {s: f"media/cars/{car}/{car}{s}.carbin" for s in ("", "_lod0", "_cockpit")}
                if keys[""] not in names or keys["_lod0"] not in names:
                    continue
                old = {s: zf.read(names[k]) for s, k in keys.items() if k in names}
                new_main, new_l0, new_ck, rep = run(old[""], old["_lod0"], old.get("_cockpit"), keep)
                print(car, "->", " | ".join(rep) or "nothing to do", flush=True)
                for s, data in (("", new_main), ("_lod0", new_l0), ("_cockpit", new_ck)):
                    if data is not None and s in old and data != old[s]:
                        updates[names[keys[s]]] = data
                        st = f"media/cars/{car}/stripped_{car}{s}.carbin"
                        if st in names:
                            updates[names[st]] = fc.build(fc.parse(data), stripped=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, len(updates), "members", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", required=True)
    ap.add_argument("--keep", type=float, default=0.4)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force", action="store_true", help="thin again even if the lid is already within 3 cm of the lens top")
    a = ap.parse_args()
    FORCE = a.force
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.keep, a.dry)
