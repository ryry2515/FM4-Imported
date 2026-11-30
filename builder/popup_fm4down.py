"""Driving-model pop-up lids taken from FM4's own closed lids, for cars whose FM4 model has no flat lid plate (popup_plate.py does the plate cars).

The importer builds each driving lid (`headlight?down`, LOD1-5) by rotating a copy of the OPEN pod shut. That copy keeps the open pod's baked
lighting (lit as a lamp facing forward, not as a lid facing up) and, on many cars, does not follow the hood line (measured up to 6 cm low at the
back). FM4's own main model holds the closed state as its own `headlight?Down` section (LOD1-5, with its own lighting): this step puts that
geometry into our driving lids, sub-mesh by sub-mesh (same material, same LOD), the way popup_plate.py did for the Z06 (tester-approved).
Sub-meshes FM4 does not have for the closed lid are not drawn. Positions are FM4's own; the hinge animation of the section is unchanged.

python popup_fm4down.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars CAR,CAR --fm4-game DIR [--fm4-content DIR ...]
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_plate as ppl
import veyron_panels as vp


def process(zf, names, car: str, fm4_main):
    key = f"media/cars/{car}/{car}.carbin"
    if key not in names:
        return None, "no main model"
    if fm4_main is None:
        return None, "FM4 original not found"
    m = fc.parse(zf.read(names[key]))
    rep, hide = [], set()
    for side in "lr":
        fsec = next((s for s in fm4_main.sections if s.name.lower() == f"headlight{side}down"), None)
        dn = next((s for s in m.sections if s.name.lower() == f"headlight{side}down"), None)
        if fsec is None or dn is None or not fsec.lod.count or not dn.lod.count:
            return None, f"{side}: no FM4 closed lid / no driving lid"
        fpos = cv._world(fsec, fsec.lod)
        fraw = np.frombuffer(cv.transcode_vertices(fsec.lod.data, fsec.lod.count), np.uint8).reshape(-1, 28).copy()
        fsub = {(x.name, x.lod): x for x in fsec.subs if x.lod >= 1}
        if not fsub:
            return None, f"{side}: FM4 lid has no LOD1+ sub-meshes"
        if any(x.lod >= 1 and (x.name, x.lod) in fsub and ppl.is_plate(dn, dn.lod, x, fpos, vp._triangles(fsub[(x.name, x.lod)]))
               for x in dn.subs if x.name == "body"):
            rep.append(f"{dn.name}: already FM4's"); continue
        first = ppl.append_vertices(dn, dn.lod, fpos, fraw)
        done = 0
        for j, x in enumerate(dn.subs):
            if x.lod < 1:
                continue
            src = fsub.get((x.name, x.lod))
            if src is None:                                             # nearest LOD of the same material, else not drawn
                cands = [l for (n, l) in fsub if n == x.name]
                if cands:
                    src = fsub[(x.name, min(cands, key=lambda l: abs(l - x.lod)))]
            if src is None:
                hide.add((m.sections.index(dn), j))
                continue
            ppl.set_triangles(x, vp._triangles(src) + first)
            x.uvxf = list(src.uvxf)
            done += 1
        rep.append(f"{dn.name}: FM4 closed lid in {done} sub-meshes" + (f", {sum(1 for h in hide if h[0] == m.sections.index(dn))} not drawn" if hide else ""))
    if hide:
        _, arr, _ = cv.draw_lists(m.header)
        arr = [[e for e in a if (e >> 16, e & 0xFFFF) not in hide] for a in arr]
        m.header = cv.set_draw_lists(m.header, arr)
    data = fc.build(m)
    back = fc.parse(data)
    up = {names[key]: data}
    st = f"media/cars/{car}/stripped_{car}.carbin"
    if st in names:
        up[names[st]] = fc.build(back, stripped=True)
    return up, "; ".join(rep)


def main(package: Path, dest: Path, cars: list[str], fm4_game: Path, fm4_content=()):
    import fm4_game as fg
    src = fg.FM4GameSource(Path(fm4_game), content=[Path(c) for c in fm4_content if Path(c).exists()])
    dest.mkdir(parents=True, exist_ok=True)
    wanted = {c.lower() for c in cars}
    done = 0
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if not mm or mm.group(1) not in wanted:
                    continue
                up, rep = process(zf, names, mm.group(1), ppl.fm4_main_of(src, mm.group(1)))
                print(f"{mm.group(1):28} {rep}", flush=True)
                if up:
                    updates.update(up)
                    done += 1
        if updates:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)
    print(f"{done} car(s) changed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    ap.add_argument("--fm4-game", type=Path, required=True)
    ap.add_argument("--fm4-content", action="append", default=[])
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.fm4_game, a.fm4_content)
