"""Replace a pop-up car's cockpit-file headlight lids with copies of the DRIVING model's closed lids.

Why: the `_cockpit` file's `headlight?down` sections are the importer's rotated copies of the whole pod; FH1 draws them BY NAME (draw lists are
ignored), in the interior cam and in photo mode, so they show up angled wrong / fighting the close-up lid (tester, 28 Nov 2026, 944 + others).
Here every sub of those cockpit sections is emptied (one degenerate triangle) and the `body` sub is pointed at a copy of the main file's LOD1
`headlight?Down` `body` (the closed lid that fits the driving hood), appended to the cockpit pool with its own vertex bytes.

    python popup_cockpit_from_driving.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars PON_TransAm_02,BMW_850CSi_96 [--dry]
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


def driving_lid(main, side: str):
    """-> (world positions, raw 28-byte vertices, triangles, uvxf) of the main file's LOD1 closed lid `body`, compacted; None if missing."""
    dn = next((s for s in main.sections if s.name.lower() == f"headlight{side}down"), None)
    if dn is None or not dn.lod.count:
        return None
    sub = next((x for x in dn.subs if x.lod == 1 and x.name == "body"), None)
    if sub is None:
        return None
    pos = cv._world(dn, dn.lod)
    tri = vp._triangles(sub)
    tri = tri[np.all(tri < len(pos), axis=1)]
    if not len(tri):
        return None
    used = np.unique(tri)
    remap = np.full(len(pos), -1, np.int64)
    remap[used] = np.arange(len(used))
    return pos[used], dn.lod.vertices()[used].copy(), remap[tri], list(sub.uvxf)


def process(zf, names, car: str, dry: bool = False, max_offset_m: float = 0.03):
    key = lambda s: f"media/cars/{car}/{car}{s}.carbin"
    if key("") not in names or key("_cockpit") not in names:
        return None, "no main / cockpit file"
    main, ck = fc.parse(zf.read(names[key("")])), fc.parse(zf.read(names[key("_cockpit")]))
    rep = []
    for side in "lr":
        src = driving_lid(main, side)
        sec = next((s for s in ck.sections if s.name.lower() == f"headlight{side}down" and s.lod0.count), None)
        if src is None or sec is None:
            return None, f"{side}: no driving lid / cockpit lid"
        wpos, raw, tri, uvxf = src
        body = next((x for x in sec.subs if x.lod == 0 and x.name == "body"), None)
        if body is None:
            return None, f"{side}: cockpit lid has no body sub"
        old = cv._world(sec, sec.lod0)
        ot = vp._triangles(body)
        ot = ot[np.all(ot < len(old), axis=1)]
        off = float(np.linalg.norm(wpos.mean(0) - old[np.unique(ot)].mean(0)))      # shell against shell
        if off > max_offset_m:
            return None, f"{side}: driving lid {off * 1000:.0f} mm away from the cockpit lid, left alone"
        rep.append(f"{side}: {len(tri)} tris from LOD1 (offset {off * 1000:.1f} mm)")
        if dry:
            continue
        first = ppl.append_vertices(sec, sec.lod0, wpos, raw)
        for sub in sec.subs:
            if sub is body:
                continue
            ppl.set_triangles(sub, np.zeros(3, dtype=np.int64))        # drawn by name: empty every other part
        ppl.set_triangles(body, tri + first)
        body.uvxf = list(uvxf)
    if dry:
        return {}, "; ".join(rep) + " (dry run)"
    data = fc.build(ck)
    back = fc.parse(data)
    updates = {names[key("_cockpit")]: data}
    st = f"media/cars/{car}/stripped_{car}_cockpit.carbin"
    st = next((v for k, v in names.items() if k == st.lower()), None)
    if st:
        updates[st] = fc.build(back, stripped=True)
    return updates, "cockpit lids replaced by the driving lids: " + "; ".join(rep)


def main(package: Path, dest: Path, cars: list[str], dry: bool):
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
                up, rep = process(zf, names, mm.group(1), dry)
                print(f"{mm.group(1):28} {rep}", flush=True)
                if up:
                    updates.update(up)
        if updates and not dry:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.dry)
