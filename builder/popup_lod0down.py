"""Photo mode draws FM4's own closed pop-up lid (the `_lod0` file's `headlight?Down` section, imported untouched from FM4) instead of the
importer's rotated copies of the open pod (`_lod0` Up + `_cockpit` Down). For cars where the rotated copies still look wrong after
popup_lidfix.py (Porsche 944 Turbo '89: dark band down the outer side of each lid, tester 28 Nov 2026).

  _lod0     every draw entry of a `headlight?Up` 'body' sub-mesh is pointed at the same side's `headlight?Down` 'body' sub-mesh; other Up entries dropped
  _cockpit  the `headlight?down` lids are not drawn
Geometry and vertex data are untouched (FM4's own closed lid, FM4's own position and lighting). Driving model untouched.

python popup_lod0down.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars por_944turbo_89
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp


def process(zf, names, car):
    key = lambda s: f"media/cars/{car}/{car}{s}.carbin"
    if key("_lod0") not in names:
        return None, "no _lod0"
    l0 = fc.parse(zf.read(names[key("_lod0")]))
    idx = {s.name.lower(): i for i, s in enumerate(l0.sections)}
    remap, rep = {}, []
    for side in "lr":
        ui, di = idx.get(f"headlight{side}up"), idx.get(f"headlight{side}down")
        if ui is None or di is None:
            return None, f"{side}: no Up/Down pair in _lod0"
        dbody = next((j for j, x in enumerate(l0.sections[di].subs) if x.name == "body" and x.lod == 0), None)
        if dbody is None:
            return None, f"{side}: Down has no body sub-mesh"
        remap[ui] = (di, dbody)
    _, arr, _ = cv.draw_lists(l0.header)
    new = []
    for a in arr:
        out = []
        for e in a:
            si, sj = e >> 16, e & 0xFFFF
            if si in remap:
                if sj < len(l0.sections[si].subs) and l0.sections[si].subs[sj].name == "body":
                    d = remap[si]
                    ent = (d[0] << 16) | d[1]
                    if ent not in out:
                        out.append(ent)
                continue
            if si in {d[0] for d in remap.values()}:
                continue                                   # any older Down entries: replaced by the body entry above
            out.append(e)
        new.append(out)
    if any((d[0] << 16 | d[1]) in a for a in new for d in remap.values()):
        l0.header = cv.set_draw_lists(l0.header, new)
    elif not any((d[0] << 16 | d[1]) in a for a in arr for d in remap.values()):
        return None, "no drawn Up or Down body entry"
    # else: already swapped by an earlier run, keep the draw lists
    # the hood's dark 'frame' trim under the lid edges reaches up to 1 cm above the lid (944: the dark band down each lid's outer side,
    # photo mode only): remove those triangles, like popup_plate.py does for the plate cars (tester-approved on the Z06)
    import numpy as np
    import popup_plate as ppl
    boxes = []
    for di, dj in remap.values():
        sec = l0.sections[di]
        p = cv._world(sec, sec.lod0)
        t = vp._triangles(sec.subs[dj]); w = p[np.unique(t[np.all(t < len(p), axis=1)])]
        lo, hi = w.min(0) - 0.015, w.max(0) + 0.015
        lo[1], hi[1] = w[:, 1].min() - 0.08, w[:, 1].max() + 0.03
        boxes.append((lo, hi))
    cut = ppl.cut_frame(l0, boxes)
    up = {}
    if key("_cockpit") in names:
        ck = fc.parse(zf.read(names[key("_cockpit")]))
        downs = {i for i, s in enumerate(ck.sections) if re.fullmatch(r"headlight[lr]down", s.name, re.I)}
        _, carr, _ = cv.draw_lists(ck.header)
        ck.header = cv.set_draw_lists(ck.header, [[e for e in a if (e >> 16) not in downs] for a in carr])
        cut += ppl.cut_frame(ck, boxes)
        objs = (("_lod0", l0), ("_cockpit", ck))
    else:
        objs = (("_lod0", l0),)
    for suf, obj in objs:
        data = fc.build(obj)
        back = fc.parse(data)
        up[names[key(suf)]] = data
        st = f"media/cars/{car}/stripped_{car}{suf}.carbin"
        if st in names:
            up[names[st]] = fc.build(back, stripped=True)
    return up, f"photo mode draws FM4's closed lid (_lod0 Down); rotated copies hidden; frame trim under the lid edges: {cut} triangles removed"


def main(package: Path, dest: Path, cars):
    dest.mkdir(parents=True, exist_ok=True)
    wanted = {c.lower() for c in cars}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if mm and mm.group(1) in wanted:
                    u, rep = process(zf, names, mm.group(1))
                    print(f"{mm.group(1):28} {rep}", flush=True)
                    if u:
                        updates.update(u)
        if updates:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c])
