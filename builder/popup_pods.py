"""Closed, level, flush pop-up headlights for FM4-imported cars (tester feedback on the Toyota Supra '92, 15-16 Nov 2026).

FH1 shows pop-up cars CLOSED in photo mode and when the lights are off, and OPENS them with the hinge animation. The importer stored the
LOD0 (photo mode) pods OPEN and left the driving model with BOTH the static open pods and the animated closed copies drawn at once, which
looked like raised wedges at an angle. For every pop-up car this step:

  1 closes the LOD0 pods (rotates each 'up' pod back about its own hinge, fitted from the LOD1 down/up pair); a pod that is already
    closed is left alone
  2 turns the lighting frames of the pod's top face to the normal of FM4's own closed lid (only the shading, no vertex moves)
  3 rolls each pod, as one rigid piece, about the car's long axis until its lid is level across the car (the Supra's shell was rolled
    the opposite way from FM4's lid, which made the two lids a V of wings); |roll| over MAX_ROLL_DEG is left alone and reported
  4 lowers each pod rigidly by --drop-mm (8 mm: the lid stood about 1 cm above the rim of the bay)
  5 photo mode draws only the pod's lid shell (the lamp inside is hidden under it anyway and flickered through at the edge), the
    driving model stops drawing the static open pods

Positions are only ever moved as a whole pod (rotation / translation), never per vertex. Pitch is deliberately NOT changed (a flatter
pitch looked worse in the left/right test). Cockpit lids are untouched. Running it twice on the same package does nothing the second
time (a car whose static open pods are already out of the driving model's draw lists is skipped).

python popup_pods.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars all|CAR,CAR] [--drop-mm 8]   (writes the changed archives to the new folder)
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation as _Rot

import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_hinge
import popup_open as po
import veyron_panels as vp

MAX_ROLL_DEG = 4.0       # only small rolls are levelled (the Supra's 2.8 deg was reviewed in game); bigger ones are probably the hood's own shape
DROP_MM = 8.0
# Cars whose DRIVING model (the animated lids) must not be lowered: FM4's own lid already sits flush with the hood rim there. Measured on
# the LOD1 model against the surrounding hood/bumper rim: RX-7 '90 -2 mm as FM4 made it, -10 mm after the 8 mm drop (tester: "sits way too
# low", 16 Nov 2026); the Supra '92 is +2 / -5 mm and was approved with the drop. The photo-mode pods (LOD0) keep the normal drop.
MAIN_DROP_MM = {"maz_rx7_90": 0.0}
# Cars whose photo-mode lid top is shaded with ONE normal (the lid's fitted plane) instead of FM4's per-vertex lid normals: the Z06 '02's lid
# shell has small creased facets (LOD0) that lit as a jagged bright patch along the top edge (tester photo, 16 Nov 2026).
SMOOTH_FRAMES = {"che_corvettez06_02"}


def hood_normal_fn(carbin, pool_attr: str, lod: int, fallback):
    """target_fn for fix_top_face_frames: the lighting normal of the car's own paint surface (section 'body', sub 'body') around each point,
    so the lid is lit like the hood it sits in (inverse-distance mean of the hood vertices within 15 cm in plan, 10 cm in height)."""
    from scipy.spatial import cKDTree
    body = next(s for s in carbin.sections if s.name.lower() == "body")
    pool = getattr(body, pool_attr)
    pos = cv._world(body, pool)
    v = pool.vertices()
    q = np.ascontiguousarray(v[:, 16:24]).view(">i2").reshape(-1, 4).astype(np.float64) / 32767
    ids = set()
    for sub in body.subs:
        if sub.lod == lod and sub.name == "body":
            t = vp._triangles(sub)
            ids |= set(np.unique(t[np.all(t < len(pos), axis=1)]).tolist())
    ids = np.array(sorted(ids), dtype=int)
    ids = ids[np.linalg.norm(q[ids], axis=1) > 0.5]
    n = _Rot.from_quat(q[ids]).as_matrix()[:, :, 0]
    n[n[:, 1] < 0] *= -1
    up = n[:, 1] > 0.4                       # paint facing up: not the bay walls
    hp, hn = pos[ids][up], n[up]
    tree = cKDTree(hp[:, [0, 2]])

    def fn(points):
        out = np.tile(np.asarray(fallback, np.float64), (len(points), 1))
        for k, p in enumerate(points):
            idx = [j for j in tree.query_ball_point([p[0], p[2]], 0.15) if abs(hp[j, 1] - p[1]) < 0.10]
            if idx:
                d = np.hypot(hp[idx, 0] - p[0], hp[idx, 2] - p[2])
                w = 1.0 / (d + 0.02)
                out[k] = (hn[idx] * w[:, None]).sum(0)
        return out
    return fn


def plane_normal(coef) -> np.ndarray:
    """Unit normal (pointing up) of the plane y = a + b*(x-xm) + c*(z-zm) from top_plane()."""
    n = np.array([-coef[1], 1.0, -coef[2]])
    return n / np.linalg.norm(n)


def top_plane(sec, pool, lod):
    """(coef a + b*(x-xm) + c*(z-zm), xm, zm) of the top-facing 'body' triangles of a pod, area weighted."""
    pos = cv._world(sec, pool)
    P, A = [], []
    for sub in sec.subs:
        if sub.name == "body" and sub.lod == lod:
            t = vp._triangles(sub)
            t = t[np.all(t < len(pos), axis=1)]
            tri = pos[t]
            fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            ln = np.linalg.norm(fn, axis=1)
            sel = (ln > 1e-12) & (np.abs(fn[:, 1]) > 0.8 * np.maximum(ln, 1e-12))
            P.append(tri[sel].mean(1))
            A.append(ln[sel] / 2)
    if not P:
        return None
    P, A = np.concatenate(P), np.concatenate(A)
    xm, zm = np.average(P[:, 0], weights=A), np.average(P[:, 2], weights=A)
    M = np.c_[np.ones(len(P)), P[:, 0] - xm, P[:, 2] - zm]
    w = np.sqrt(A)
    coef, *_ = np.linalg.lstsq(M * w[:, None], P[:, 1] * w, rcond=None)
    return coef, xm, zm


def lid_vertex_normals(l0, side):
    sec = po.section(l0, f"headlight{side}Down")
    if sec is None or not sec.lod0.count:
        return None, None
    pos = cv._world(sec, sec.lod0)
    n = np.zeros_like(pos)
    for sub in sec.subs:
        if sub.lod == 0 and sub.name == "body":
            t = vp._triangles(sub)
            t = t[np.all(t < len(pos), axis=1)]
            fn = np.cross(pos[t[:, 1]] - pos[t[:, 0]], pos[t[:, 2]] - pos[t[:, 0]])
            fn[fn[:, 1] < 0] *= -1
            for k in range(3):
                np.add.at(n, t[:, k], fn)
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-12
    n[ok] /= ln[ok, None]
    return pos[ok], n[ok]


def fix_top_face_frames(sec, lidpos, lidn, fixed=None, pool=None, lods=(0,), target_fn=None, only_top=True) -> int:
    """Turn the lighting frame (first axis = normal) of the pod's top-face vertices to FM4's lid normal there. Positions untouched.
    fixed: one normal (x, y, z) used for every top-face vertex instead (smooth shading, see SMOOTH_FRAMES).
    pool / lods: the vertex pool and sub-mesh LODs to treat (default the photo-mode pool, LOD0; the driving model is sec.lod, lods 1..5).
    target_fn(positions) -> normals: per-vertex targets computed from the vertex positions (see hood_normal_fn)."""
    pool = sec.lod0 if pool is None else pool
    pos = cv._world(sec, pool)
    v = pool.vertices().copy()
    q = np.ascontiguousarray(v[:, 16:24]).view(">i2").reshape(-1, 4).astype(np.float64) / 32767
    ids, gn = set(), np.zeros_like(pos)
    for sub in sec.subs:
        if sub.lod in lods and sub.name == "body":
            t = vp._triangles(sub)
            t = t[np.all(t < len(pos), axis=1)]
            fn = np.cross(pos[t[:, 1]] - pos[t[:, 0]], pos[t[:, 2]] - pos[t[:, 0]])
            fn[fn[:, 1] < 0] *= -1
            for k in range(3):
                np.add.at(gn, t[:, k], fn)
            ids |= set(np.unique(t).tolist())
    ids = np.array(sorted(ids), dtype=int)
    if not len(ids):
        return 0
    gu = gn[ids] / np.maximum(np.linalg.norm(gn[ids], axis=1, keepdims=True), 1e-12)
    keep = (np.linalg.norm(q[ids], axis=1) > 0.5) if not only_top else ((gu[:, 1] > 0.6) & (np.linalg.norm(q[ids], axis=1) > 0.5))
    ids = ids[keep]
    if not len(ids):
        return 0
    target = np.zeros((len(ids), 3))
    if target_fn is not None:
        target = target_fn(pos[ids])
    elif fixed is not None:
        target[:] = np.asarray(fixed, np.float64)
    else:
        for k, i in enumerate(ids):
            d = np.hypot(lidpos[:, 0] - pos[i, 0], lidpos[:, 2] - pos[i, 2])
            j = np.argsort(d)[:3]
            w = 1.0 / (d[j] + 1e-3)
            target[k] = (lidn[j] * w[:, None]).sum(0)
    target /= np.maximum(np.linalg.norm(target, axis=1, keepdims=True), 1e-12)
    m0 = _Rot.from_quat(q[ids]).as_matrix()[:, :, 0]
    tgt = target * np.where(np.einsum("ij,ij->i", m0, target) < 0, -1.0, 1.0)[:, None]
    ax = np.cross(m0, tgt)
    s = np.linalg.norm(ax, axis=1)
    ang = np.arctan2(s, np.einsum("ij,ij->i", m0, tgt))
    rv = ax / np.maximum(s, 1e-12)[:, None] * ang[:, None]
    nq = (_Rot.from_rotvec(rv) * _Rot.from_quat(q[ids])).as_quat()
    flip = np.sign(nq[:, 3]) != np.sign(q[ids, 3])
    nq[flip] *= -1
    q[ids] = nq
    v[:, 16:24] = np.round(np.clip(q, -1, 1) * 32767).astype(">i2").view(np.uint8).reshape(-1, 8)
    pool.data = v.tobytes()
    if hasattr(sec, "fraw"):
        del sec.fraw
    return int(len(ids))


def translate(sec, dy_m: float):
    for pool in (sec.lod, sec.lod0):
        if not pool.count:
            continue
        pos = cv._world(sec, pool)
        pos[:, 1] += dy_m
        o = np.asarray(sec.offset, np.float64)
        bmax = np.maximum(np.abs(pos - o).max(0), 1e-3) * 1.0005
        v = pool.vertices().copy()
        v[:, :8] = cv._encode_pos(pos, sec.offset, bmax)
        pool.data = v.tobytes()
        sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw


def process(zf, names, car: str, drop_m: float):
    """-> ({member: new bytes}, report line) or (None, reason)."""
    a, b = f"media/cars/{car}/{car}.carbin", f"media/cars/{car}/{car}_lod0.carbin"
    ckn = f"media/cars/{car}/{car}_cockpit.carbin"
    m, l0 = fc.parse(zf.read(names[a])), fc.parse(zf.read(names[b]))
    ck = fc.parse(zf.read(names[ckn])) if ckn in names else None
    names_m = [s.name for s in m.sections]
    _, marrays, _ = cv.draw_lists(m.header)
    mup = {i for i, s in enumerate(m.sections) if re.fullmatch(r"headlight[lr]up", s.name, re.I)}
    if not mup or not any(po.section(l0, f"headlight{s}Up") is not None for s in "LR"):
        return None, "no pop-up pair"
    if not any((e >> 16) in mup for arr in marrays for e in arr):
        return None, "already done (static open pods are not drawn)"
    # 1 close the LOD0 pods (hinges come from the untouched LOD1 pair)
    hinge, rep = {}, []
    for side in "LR":
        up0 = po.section(l0, f"headlight{side}Up")
        if up0 is None or not up0.lod0.count:
            continue
        st = po.state(l0, m, side, ck)
        if st == "open":
            h = po.hinge_from_lod1(m, side)
            if h is None:
                return None, f"{side}: no exact hinge - left alone"
            popup_hinge.rotate_section(up0, -h["angle_rad"], np.asarray(h["pivot"]), np.asarray(h["axis"]))
            rep.append(f"{side} closed {np.degrees(h['angle_rad']):.0f} deg")
        elif st is None:
            return None, f"{side}: cannot tell open from closed - left alone"
    # 2 shading, 3 level roll (one rigid piece), 4 drop
    for side in "LR":
        up0 = po.section(l0, f"headlight{side}Up")
        if up0 is None or not up0.lod0.count:
            continue
        lp, ln = lid_vertex_normals(l0, side)
        tp = top_plane(up0, up0.lod0, 0)
        if car.lower() in SMOOTH_FRAMES and tp is not None:
            fb = plane_normal(tp[0])
            fix_top_face_frames(up0, lp, ln, target_fn=hood_normal_fn(l0, "lod0", 0, fb))
            for sec in (s for s in m.sections if re.fullmatch(rf"headlight{side}(up|down)", s.name, re.I)):
                fix_top_face_frames(sec, None, None, pool=sec.lod, lods=(1, 2, 3, 4, 5), target_fn=hood_normal_fn(m, "lod", 1, fb))
        elif lp is not None:
            fix_top_face_frames(up0, lp, ln)
        roll = 0.0
        if tp is not None:
            coef, xm, zm = tp
            cur = np.degrees(np.arctan(coef[1]))
            if abs(cur) <= MAX_ROLL_DEG:
                roll = -np.arctan(coef[1])
                pivot = np.array([xm, float(coef[0]), zm])
                targets = [up0] + [s for s in m.sections if re.fullmatch(rf"headlight{side}(up|down)", s.name, re.I)]
                for sec in targets:
                    popup_hinge.rotate_section(sec, roll, pivot, np.array([0.0, 0.0, 1.0]))
            else:
                rep.append(f"{side} roll {cur:+.1f} deg too large, not levelled")
        main_drop = MAIN_DROP_MM.get(car.lower(), drop_m * 1000.0) / 1000.0
        translate(up0, -drop_m)
        for sec in [s for s in m.sections if re.fullmatch(rf"headlight{side}(up|down)", s.name, re.I)]:
            translate(sec, -main_drop)
        rep.append(f"{side} roll {np.degrees(roll):+.1f} deg, lowered {drop_m*1000:.0f} mm (driving model {main_drop*1000:.0f} mm)")
    # 5 draw lists: photo mode = lid shell only, driving model = no static open pods
    _, larr, _ = cv.draw_lists(l0.header)
    lup = {i for i, s in enumerate(l0.sections) if re.fullmatch(r"headlight[lr]up", s.name, re.I)}
    larr = [[e for e in arr if (e >> 16) not in lup or ((e & 0xFFFF) < len(l0.sections[e >> 16].subs) and l0.sections[e >> 16].subs[e & 0xFFFF].name == "body")] for arr in larr]
    l0.header = cv.set_draw_lists(l0.header, larr)
    marrays = [[e for e in arr if (e >> 16) not in mup] for arr in marrays]
    m.header = cv.set_draw_lists(m.header, marrays)
    updates = {}
    for member, obj in ((a, m), (b, l0)):
        data = fc.build(obj)
        fc.parse(data)
        updates[names[member]] = data
        stripped = member.rsplit("/", 1)[0] + "/stripped_" + member.rsplit("/", 1)[1]
        if stripped in names:
            updates[names[stripped]] = fc.build(fc.parse(data), stripped=True)
    return updates, "; ".join(rep)


def main(package: Path, dest: Path, cars: list[str], drop_mm: float):
    dest.mkdir(parents=True, exist_ok=True)
    every = cars == ["all"]
    wanted = {c.lower() for c in cars}
    done = 0
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if not mm or (not every and mm.group(1) not in wanted):
                    continue
                car = mm.group(1)
                if f"media/cars/{car}/{car}_lod0.carbin" not in names:
                    continue
                if not re.search(rb"headlight[LR][Uu][Pp]", zf.read(names[k])):
                    continue
                up, rep = process(zf, names, car, drop_mm / 1000.0)
                print(f"{car:30} {rep}", flush=True)
                if up:
                    updates.update(up)
                    done += 1
        if updates:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)
    print(f"{done} pop-up car(s) changed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", default="all")
    ap.add_argument("--drop-mm", type=float, default=DROP_MM)
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.drop_mm)
