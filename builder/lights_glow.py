"""Put each taillight's glow point on its own lamp.

A car's lights are 32-byte records in its main model (see fm4_import.lights_to_lenses). The importer spreads a side's red
records over the lit tail surface "outer to inner"; where a side has TWO separate round lamps (Corvette Z06: four lamps) the
middle record lands in the gap between them, so the glow sits on the bodywork between the lamps.

For every rear red record that is not on a lit lamp, this moves it to the centre of the nearest lit lamp (preferring a lamp that
has no record yet). Records already on a lamp, front lights and reverse lights are not touched.
Lamps = connected pieces of the lit tail meshes (taillight2S / tail_light* / brake*), concentric pieces merged.

python lights_glow.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars CAR,CAR] [--dry]
"""
from __future__ import annotations

import argparse
import re
import struct
import zipfile
from pathlib import Path

import numpy as np

import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp
import lights_split as ls

LIT = re.compile(r"(taillight2S|tail_light|brake)", re.I)
ON_LAMP = 0.035          # a record closer than this to a lit vertex counts as on its lamp (m)
MIN_WIDTH = 0.08         # a lamp piece narrower than this is a bulb stub, merged into its lamp
MERGE = 0.06             # pieces whose centres are closer than this are one lamp
MAX_DROP = 0.12          # a record only moves to a lamp at about its own height (m)
FRONT_TOL = 0.03         # a headlight glow point further than this from its bulb centre is moved onto the bulb (m)
FRONT_ON = False         # front glow points are only touched with --front (31 Oct: it moved the Z06's glow to the wrong pose)


HEAD = re.compile(r"(head_light|oldhead|hidhead|xenonhead)$", re.I)


def lamps(lod0: bytes, kind=LIT, rear: bool = True):
    """-> {side: ([lamp centres (light space)], lit vertices (light space))}"""
    out = {-1: [], 1: []}
    verts = {-1: [], 1: []}
    for sec in fc.parse(lod0).sections:
        if not sec.lod0.count:
            continue
        pos = cv._world(sec, sec.lod0)
        for sub in sec.subs:
            if sub.lod != 0 or not kind.match(sub.name):
                continue
            tris = vp._triangles(sub)
            tris = tris[np.all(tris < len(pos), axis=1)]
            zmean = pos[tris][:, :, 2].mean(1)
            tris = tris[(zmean > 0.2) if rear else (zmean < -0.2)]      # rear half / front half
            if not len(tris):
                continue
            piece = ls.pieces(tris, pos)
            for p in np.unique(piece):
                pts = pos[np.unique(tris[piece == p])]
                cx = float(pts[:, 0].mean())
                if abs(cx) < 0.2:                                     # centre piece: not a side lamp
                    continue
                side = -1 if cx < 0 else 1
                c = (cx, float(pts[:, 1].mean()), -float(pts[:, 2].mean()))
                out[side].append((c, float(np.ptp(pts[:, 0]))))
                verts[side].append(np.column_stack([pts[:, 0], pts[:, 1], -pts[:, 2]]))
    result = {}
    for side in (-1, 1):
        groups = []
        if rear:
            for c, w in sorted(out[side], key=lambda t: -t[1]):       # widest first: a lamp's disc before its bulb stub
                for g in groups:
                    if np.hypot(g[0] - c[0], g[1] - c[1]) < MERGE:
                        break
                else:
                    if w >= MIN_WIDTH:
                        groups.append(c + (w,))
        else:                                                         # headlights: a bulb is often many small pieces; cluster them
            clusters = []
            for pts in verts[side]:
                c = pts.mean(0)
                for cl in clusters:
                    if np.hypot(cl["c"][0] - c[0], cl["c"][1] - c[1]) < 0.12:
                        cl["pts"].append(pts); cl["c"] = np.vstack(cl["pts"]).mean(0)
                        break
                else:
                    clusters.append({"c": c, "pts": [pts]})
            for cl in clusters:
                allp = np.vstack(cl["pts"])
                if len(allp) >= 6:
                    groups.append((float(allp[:, 0].mean()), float(allp[:, 1].mean()), float(allp[:, 2].mean()), float(np.ptp(allp[:, 0]))))
        result[side] = (groups, np.vstack(verts[side]) if verts[side] else np.zeros((0, 3)))
    return result


def glow(main: bytes, lod0: bytes):
    """-> (new main, [moves]) or (main, [])"""
    lights, count = cv.lights_of(main)
    found = {False: lamps(lod0), True: lamps(lod0, HEAD, rear=False)}   # keyed by "front"
    out, moves = bytearray(lights), []
    claimed = {(f, s): set() for f in (False, True) for s in (-1, 1)}
    todo = []
    for i in range(count):
        x, y, z = struct.unpack_from(">3f", out, i * 32)
        dz, = struct.unpack_from(">h", out, i * 32 + 16)
        r, g, b = out[i * 32 + 22:i * 32 + 25]
        front = dz > 0 if dz else z > 0
        if g > 0x40 and b > 0x40 and not front:                       # reverse lamps are left alone
            continue
        if front and not FRONT_ON:      # off by default: a pop-up car's glow belongs to its raised (LOD1) lamp, not the LOD0 one
            continue
        side = -1 if x < 0 else 1
        groups, verts = found[front][side]
        # rear: one lamp per side is left as it is; front: a glow more than 5 cm off its bulb is brought onto it
        if not groups or not len(verts) or (not front and len(groups) < 2):
            continue
        dist = [np.hypot(c[0] - x, c[1] - y) for c in groups]
        k = int(np.argmin(dist))
        if dist[k] <= (FRONT_TOL if front else max(0.04, 0.4 * groups[k][3])):    # on the lamp
            claimed[(front, side)].add(k)
        else:
            todo.append((i, front, side, x, y, z))
    for i, front, side, x, y, z in todo:
        groups = [g for g in found[front][side][0] if abs(g[1] - y) <= MAX_DROP]    # same row of lamps only
        if not groups:
            continue
        order = sorted(range(len(groups)), key=lambda k: (k in claimed[(front, side)], np.hypot(groups[k][0] - x, groups[k][1] - y)))
        k = order[0]
        claimed[(front, side)].add(k)
        cx, cy, cz, _ = groups[k]
        if front and out[i * 32 + 19] == 4:
            cz += 0.02                                                # FH1 projects the beam from 2 cm ahead of the glow
        struct.pack_into(">3f", out, i * 32, cx, cy, cz)
        moves.append(f"{'F' if front else 'R'}{i}: ({x:.2f},{y:.2f},{z:.2f}) -> ({cx:.2f},{cy:.2f},{cz:.2f})")
    if not moves:
        return main, []
    model = fc.parse(main)
    model.header = model.header[:0x158] + bytes(out) + model.header[0x158 + len(lights):]
    return fc.build(model), moves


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
                m = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if not m or (cars and m.group(1) not in cars):
                    continue
                car = m.group(1)
                lod0 = names.get(f"media/cars/{car}/{car}_lod0.carbin")
                if not lod0:
                    continue
                try:
                    new, moves = glow(zf.read(n), zf.read(lod0))
                except Exception as e:              # noqa: BLE001 - report and leave the car alone
                    print(f"{car}: skipped ({e})")
                    continue
                if not moves:
                    continue
                changed.append(car)
                print(f"{car}: {len(moves)} glow points moved: " + "; ".join(moves), flush=True)
                updates[n] = new
                stripped = f"media/cars/{car}/stripped_{car}.carbin"
                if stripped in names:
                    updates[names[stripped]] = fc.build(fc.parse(new), stripped=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)
    print("cars changed:", len(changed))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", default="")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--front", action="store_true", help="also move headlight glow points onto their bulbs (not for pop-up cars)")
    a = ap.parse_args()
    FRONT_ON = a.front
    main(a.package, a.destination, {c.lower() for c in a.cars.split(",") if c} or None, a.dry)
