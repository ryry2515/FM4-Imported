"""Stop the red strip between a car's taillights from glowing.

FM4 modelled some cars' rear lights as ONE mesh with both lamps and the red reflector strip between them. After the light
remap (taillight2S) the whole mesh glows at night, strip included (Corvette Z06). Here every taillight2S sub is split into
connected pieces; when a sub holds a lamp on each side AND a piece in the middle, the middle piece becomes
detail_glass_red (red, never lit). A sub with only a centre piece (a high-mounted brake light) is left alone.
Same model-edit method as veyron_panels.split_model (strip indices, the new sub added to the draw lists).

python lights_split.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars CAR,CAR] [--dry]
"""
from __future__ import annotations

import argparse
import copy
import re
import zipfile
from pathlib import Path

import numpy as np

import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp

SIDE_MIN = 0.30      # a lamp piece counts as a side lamp when |centre x| is above this (m)
CENTRE_MAX = 0.20    # a piece is "the strip between the lamps" when |centre x| is below this (m)
TARGET = "detail_glass_red"
SOURCE = "taillight2S"


def pieces(tris: np.ndarray, pos: np.ndarray):
    """Connected pieces of a triangle list; vertices that sit at the same place count as one."""
    key = np.round(pos[:, :3] * 1000).astype(np.int64)
    _, weld = np.unique(key, axis=0, return_inverse=True)
    weld = weld.ravel()
    parent = np.arange(weld.max() + 1)

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    t = weld[tris]
    for a, b, c in t:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    return np.array([find(a) for a in t[:, 0]])


def classify(tris: np.ndarray, pos: np.ndarray):
    """-> (piece id per triangle, {piece id: (centre x, width)}), or None when the sub is not 'lamp + centre + lamp'."""
    piece = pieces(tris, pos)
    info = {}
    for p in np.unique(piece):
        pts = pos[np.unique(tris[piece == p])]
        info[p] = (float(pts[:, 0].mean()), float(np.ptp(pts[:, 0])))
    left = any(cx < -SIDE_MIN for cx, _ in info.values())
    right = any(cx > SIDE_MIN for cx, _ in info.values())
    centre = [p for p, (cx, _) in info.items() if abs(cx) < CENTRE_MAX]
    return (piece, info, centre) if left and right and centre else None


def split(data: bytes) -> tuple[bytes, int]:
    car = fc.parse(data)
    additions, moved = {}, 0
    for si, section in enumerate(car.sections):
        for bi, sub in enumerate(list(section.subs)):
            if sub.name != SOURCE:
                continue
            pool = section.lod0 if sub.lod == 0 else section.lod
            if not pool.count:
                continue
            pos = cv._world(section, pool)
            tris = vp._triangles(sub)
            tris = tris[np.all(tris < len(pos), axis=1)]
            if not len(tris):
                continue
            cls = classify(tris, pos)
            if not cls:
                continue
            piece, _, centre = cls
            sel = np.isin(piece, centre)
            strip = copy.deepcopy(sub)
            strip.name = TARGET
            strip.index_type = sub.index_type = 6
            strip.index_size = sub.index_size = 4
            strip.indices = vp._as_strips(tris[sel])
            sub.indices = vp._as_strips(tris[~sel])
            additions[(si << 16) | bi] = (si << 16) | len(section.subs)
            section.subs.append(strip)
            moved += int(sel.sum())
    if not moved:
        return data, 0
    _, arrays, _ = cv.draw_lists(car.header)
    car.header = cv.set_draw_lists(car.header, [
        [v for e in array for v in ([e, additions[e]] if e in additions else [e])] for array in arrays])
    out = fc.build(car)
    chk = fc.parse(out)
    _, arrays, _ = cv.draw_lists(chk.header)
    assert all((e >> 16) < len(chk.sections) and (e & 65535) < len(chk.sections[e >> 16].subs) for a in arrays for e in a)
    return out, moved


def main(package: Path, destination: Path | None, cars: set[str] | None, dry: bool):
    if destination and not dry:
        if destination.exists():
            raise SystemExit(f"{destination} exists")
        destination.mkdir(parents=True)
    changed = []
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k, n in names.items():
                m = re.fullmatch(r"media/cars/([^/]+)/\1(_lod0)?\.carbin", k)
                if not m or (cars and m.group(1) not in cars):
                    continue
                raw = zf.read(n)
                out, moved = split(raw)
                if not moved:
                    continue
                changed.append(m.group(1))
                print(f"{m.group(1)}{m.group(2) or ''}: {moved} triangles -> {TARGET}", flush=True)
                updates[n] = out
                stripped = f"media/cars/{m.group(1)}/stripped_{m.group(1)}{m.group(2) or ''}.carbin"
                if stripped in names:
                    updates[names[stripped]] = fc.build(fc.parse(out), stripped=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)
    print("cars changed:", len(set(changed)), sorted(set(changed))[:60])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", default="")
    ap.add_argument("--dry", action="store_true", help="only report what would change")
    a = ap.parse_args()
    main(a.package, a.destination, {c.lower() for c in a.cars.split(",") if c} or None, a.dry)
