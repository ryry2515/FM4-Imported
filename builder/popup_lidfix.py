"""One lid per side in photo mode for pop-up cars whose closed lid is FM4's own full pod copy (RX-7 '90 first; tester 24 Nov 2026: pale/wavy lids).

Photo mode drew up to three overlapping lid shells per side at slightly different heights (the `_lod0` Up pod lowered 8 mm by popup_pods, the
`_lod0` Down pod, and the `_cockpit` Down pod 8 mm higher, each with lamp/glass parts under it): they z-fight, which reads as wavy shading and a dark
panel. This step, like popup_plate.py does for cars with a flat FM4 plate:
  _cockpit  the Down pods are lowered by the same 8 mm as the `_lod0` pods and only their `body` (paint shell) is drawn
  _lod0     the full Down pods are not drawn (the Up pod's body, already closed and lowered, stays)
Driving model, lighting frames and vertex data are untouched.

python popup_lidfix.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars maz_rx7_90 [--drop-mm 8]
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
import popup_pods as pp
import veyron_panels as vp


def po_section(obj, name):
    return next((s for s in obj.sections if s.name.lower() == name.lower()), None)


def level_driving(m, pitch_deg: float):
    """Rotate each driving lid (down + static up copy of a side) rigidly about the car's X axis through its own centre, so its front and
    back edges sit level with the hood/bumper rim around it (RX-7 '90 measured +9 mm front / -8 mm back). Positions move only as a whole piece."""
    import numpy as np
    import popup_hinge
    for side in "lr":
        secs = [s for s in m.sections if re.fullmatch(rf"headlight{side}(up|down)", s.name, re.I)]
        dn = next((s for s in secs if s.name.lower().endswith("down")), None)
        if dn is None:
            continue
        body = next(x for x in dn.subs if x.name == "body" and x.lod == 1)
        pos = cv._world(dn, dn.lod)
        P = pos[np.unique(vp._triangles(body))]
        pivot = P.mean(0)
        for s in secs:
            popup_hinge.rotate_section(s, np.radians(pitch_deg), pivot, np.array([1.0, 0.0, 0.0]))


def driving_from_lod0(m, ck, dy_m: float) -> str:
    """Replace the driving lids' paint shell (`body`, LOD1-5) with the photo-mode lid (the `_cockpit` Down pod's `body` sub, LOD0) moved up by
    dy_m: the LOD1 shell is a crude copy of it. Lamp/housing parts of the driving pod stay. Vertex bytes (incl. lighting) are the LOD0 lid's own."""
    import popup_plate as ppl
    rep = []
    for side in "lr":
        src = next((s for s in ck.sections if s.name.lower() == f"headlight{side}down"), None)
        dn = next((s for s in m.sections if s.name.lower() == f"headlight{side}down"), None)
        if src is None or dn is None or not dn.lod.count:
            rep.append(f"{side}: missing")
            continue
        sbody = next(x for x in src.subs if x.lod == 0 and x.name == "body")
        wpos, raw, tri = ppl.plate_mesh(src)
        wpos = wpos.copy()
        wpos[:, 1] += dy_m
        first = ppl.append_vertices(dn, dn.lod, wpos, raw)
        n = 0
        for sub in dn.subs:
            if sub.name == "body" and sub.lod >= 1:
                ppl.set_triangles(sub, tri + first)
                sub.uvxf = list(sbody.uvxf)
                n += 1
        up = next((s for s in m.sections if s.name.lower() == f"headlight{side}up"), None)   # static open copy is not drawn; left as it is
        rep.append(f"{dn.name}: LOD0 lid ({len(tri)} tris) in {n} LODs")
    return "; ".join(rep)


def process(zf, names, car: str, drop_m: float, pitch_deg: float = 0.0, from_lod0: bool = False, dy_m: float = 0.0):
    key = lambda s: f"media/cars/{car}/{car}{s}.carbin"
    if key("_lod0") not in names or key("_cockpit") not in names:
        return None, "no _lod0 / _cockpit"
    m = fc.parse(zf.read(names[key("")]))
    l0, ck = fc.parse(zf.read(names[key("_lod0")])), fc.parse(zf.read(names[key("_cockpit")]))
    # cockpit: same drop as the _lod0 pods, paint shell only
    downs = [i for i, s in enumerate(ck.sections) if re.fullmatch(r"headlight[lr]down", s.name, re.I)]
    if not downs:
        return None, "no cockpit lids"
    import numpy as np
    import popup_hinge

    def plane(sec, pool):
        t = pp.top_plane(sec, pool, 0)
        return t

    # match each cockpit lid to the _lod0 Up pod of the same side (the one popup_pods closed, levelled and lowered): same roll, same pitch,
    # same height. Idempotent: a lid that already matches is not moved (measured: RX-7 '90 identical, BMW M1 / Pantera / Starion cockpit roll 2.5-3 deg off).
    moved = []
    for i in downs:
        sec = ck.sections[i]
        side = sec.name[9]
        up = po_section(l0, f"headlight{side}Up")
        if up is None or not up.lod0.count:
            return None, f"no _lod0 Up pod for {side}"
        tu, tc = plane(up, up.lod0), plane(sec, sec.lod0)
        if tu is None or tc is None:
            return None, "no lid top plane (hidden-headlight car?): left alone"
        (au, bu, cu), xu, zu = tu[0], tu[1], tu[2]
        for axis, k in ((np.array([0.0, 0.0, 1.0]), 1), (np.array([1.0, 0.0, 0.0]), 2)) * 4:      # repeated: turning one axis shifts the other a little
            (a, b, c), xm, zm = plane(sec, sec.lod0)[0], *plane(sec, sec.lod0)[1:]
            cur = np.arctan((b, c)[k - 1])
            want = np.arctan((bu, cu)[k - 1])
            if abs(want - cur) < np.radians(0.05):
                continue
            pivot = np.array([xm, float(a), zm])
            best = None
            for sgn in (1.0, -1.0):                        # rotation sign differs per axis: keep the one that closes the gap
                import copy
                trial = copy.deepcopy(sec)
                popup_hinge.rotate_section(trial, sgn * (want - cur), pivot, axis)
                tt = plane(trial, trial.lod0)
                err = abs(np.arctan((tt[0][1], tt[0][2])[k - 1]) - want)
                if best is None or err < best[0]:
                    best = (err, sgn)
            popup_hinge.rotate_section(sec, best[1] * (want - cur), pivot, axis)
        (a, b, c), xm, zm = plane(sec, sec.lod0)[0], *plane(sec, sec.lod0)[1:]
        dy = au - (a + b * (xu - xm) + c * (zu - zm))
        if abs(dy) > 1e-5:
            pp.translate(sec, dy)
        tf = plane(sec, sec.lod0)
        moved.append(f"{side}: roll {np.degrees(np.arctan(tf[0][1])):+.1f}/{np.degrees(np.arctan(bu)):+.1f} pitch {np.degrees(np.arctan(tf[0][2])):+.1f}/{np.degrees(np.arctan(cu)):+.1f} dy {dy*1000:+.1f} mm")
    extra = ""
    if from_lod0:
        extra = " | driving: " + driving_from_lod0(m, ck, dy_m)
    if pitch_deg:
        level_driving(m, pitch_deg)
    _, arr, _ = cv.draw_lists(ck.header)
    arr = [[e for e in a if (e >> 16) not in downs or ck.sections[e >> 16].subs[e & 0xFFFF].name == "body"] for a in arr]
    ck.header = cv.set_draw_lists(ck.header, arr)
    # _lod0: no full Down pods
    l0d = {i for i, s in enumerate(l0.sections) if re.fullmatch(r"headlight[lr]down", s.name, re.I)}
    _, arr, _ = cv.draw_lists(l0.header)
    arr = [[e for e in a if (e >> 16) not in l0d] for a in arr]
    l0.header = cv.set_draw_lists(l0.header, arr)
    updates = {}
    for suffix, obj in (("", m), ("_lod0", l0), ("_cockpit", ck)):
        if suffix == "" and not (pitch_deg or from_lod0):
            continue
        data = fc.build(obj)
        back = fc.parse(data)
        updates[names[key(suffix)]] = data
        st = f"media/cars/{car}/stripped_{car}{suffix}.carbin"
        if st in names:
            updates[names[st]] = fc.build(back, stripped=True)
    return updates, "cockpit lids matched to the _lod0 pods (" + "; ".join(moved) + ") + body only; _lod0 Down pods not drawn" + extra


def main(package: Path, dest: Path, cars: list[str], drop_mm: float, pitch_deg: float = 0.0, from_lod0: bool = False, dy_mm: float = 0.0):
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
                up, rep = process(zf, names, mm.group(1), drop_mm / 1000.0, pitch_deg, from_lod0, dy_mm / 1000.0)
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
    ap.add_argument("--drop-mm", type=float, default=8.0)
    ap.add_argument("--pitch-deg", type=float, default=0.0, help="level the DRIVING lids by rotating them about X (negative = front down)")
    ap.add_argument("--driving-from-lod0", action="store_true", help="the driving lids use the photo-mode lid shell")
    ap.add_argument("--dy-mm", type=float, default=0.0, help="raise the copied lid by this much (positive = up)")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.drop_mm, a.pitch_deg, a.driving_from_lod0, a.dy_mm)
