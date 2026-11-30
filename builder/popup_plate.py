"""Closed pop-up headlights drawn with FM4's own flat lid plate (tester-approved on the Corvette Z06 '02, 21 Nov 2026).

FM4 stores a pop-up headlight as two states swapped by visibility: `headlight?Up` = the complete lamp pod (open) and, on some cars,
`headlight?Down` in `_lod0.carbin` = a FLAT LID PLATE that sits flush in the hood (closed). The importer builds the closed lid by rotating
a copy of the whole Up pod into `_cockpit.carbin` and into the driving model. A rotated pod is not a flat lid: on the Z06 it showed a
crest, a notch and trim/glass in the gaps. Photo mode draws the `_cockpit` file (and `_lod0`), so the plate has to be there.

For every car whose `_lod0` Down section is a plate (no lamp materials, far fewer vertices than the pod):
  cockpit   the plate's vertices are appended to the cockpit `headlight?down` pool; its `body` sub-mesh is re-pointed to the plate; only
            `body` is drawn (the rotated pod's lamp/glass/trim parts are not)
  _lod0     the open pods (`headlight?up`) are not drawn (they would double the lid)
  frame     FM4 'frame' trim triangles under the lid edges (cockpit + _lod0 files) are removed: they showed as blue strips in the gaps
  driving   left alone (DRIVING = False): the LOD0 plate does not fit the driving model's LOD1 hood opening
Positions keep the plate's own FM4 placement (measured flush on the Z06: median -2.5 mm against the hood surface); its baked lighting
(vertex bytes 24-27) is copied as it is. Cars whose Down section is a full pod copy are left alone (there the pod IS the lid).

python popup_plate.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars all|CAR,CAR]   (writes the changed archives)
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
import veyron_panels as vp

LAMP = {"oldhead", "head_light", "hidhead", "xenonhead", "detail_glass_clear", "glass", "lights_glass"}
DRIVING = False           # see the note in process(): the plate does not fit the driving model


def plate_section(l0, side: str):
    """The `_lod0` Down section if it is a flat plate, else None."""
    dn = next((s for s in l0.sections if s.name.lower() == f"headlight{side}down"), None)
    up = next((s for s in l0.sections if s.name.lower() == f"headlight{side}up"), None)
    if dn is None or not dn.lod0.count:
        return None
    if {x.name for x in dn.subs} & LAMP or (up is not None and dn.lod0.count >= 0.5 * up.lod0.count):
        return None
    if not any(x.lod == 0 and x.name == "body" for x in dn.subs):
        return None
    return dn


def plate_mesh(plate):
    """-> (world positions, raw 28-byte vertices, triangles) of the plate's `body` sub, compacted."""
    sub = next(x for x in plate.subs if x.lod == 0 and x.name == "body")
    pos = cv._world(plate, plate.lod0)
    tri = vp._triangles(sub)
    tri = tri[np.all(tri < len(pos), axis=1)]
    used = np.unique(tri)
    remap = np.full(len(pos), -1, np.int64)
    remap[used] = np.arange(len(used))
    return pos[used], plate.lod0.vertices()[used].copy(), remap[tri]


def append_vertices(sec, pool, wpos, raw) -> int:
    """Append vertices (world positions + raw bytes) to a section's pool; -> index of the first appended vertex."""
    old = pool.vertices().copy()
    allpos = np.vstack([cv._world(sec, pool), wpos])
    o = np.asarray(sec.offset, np.float64)
    bmax = np.maximum(np.abs(allpos - o).max(0), 1e-3) * 1.0005
    allv = np.vstack([old, raw])
    allv[:, :8] = cv._encode_pos(allpos, sec.offset, bmax)
    pool.data = allv.tobytes()
    pool.count = len(allv)
    sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw
    return len(old)


def is_plate(sec, pool, sub, wpos, tri) -> bool:
    """True when the sub-mesh already draws the plate (same triangle count, same centre): makes the step safe to run twice."""
    cur = vp._triangles(sub)
    pos = cv._world(sec, pool)
    cur = cur[np.all(cur < len(pos), axis=1)]
    return len(cur) == len(tri) and bool(np.allclose(pos[cur].mean((0, 1)), wpos[tri].mean((0, 1)), atol=1e-3))


def cut_frame(c, boxes) -> int:
    """Remove LOD0 'frame' triangles (not in the headlight sections) with a vertex inside one of the boxes [(lo, hi)]. -> count."""
    n = 0
    for s in c.sections:
        if s.name.lower().startswith("headlight") or not s.lod0.count:
            continue
        pos = cv._world(s, s.lod0)
        for sub in s.subs:
            if sub.lod != 0 or sub.name != "frame":
                continue
            tri = vp._triangles(sub)
            tri = tri[np.all(tri < len(pos), axis=1)]
            hit = np.zeros(len(tri), bool)
            for lo, hi in boxes:
                inside = np.all((pos >= lo) & (pos <= hi), axis=1)
                hit |= inside[tri].any(1)
            if hit.any():
                set_triangles(sub, tri[~hit])
                n += int(hit.sum())
    return n


def set_triangles(sub, tri):
    sub.indices = np.asarray(tri, dtype=">u4" if sub.index_size == 4 else ">u2").reshape(-1)
    sub.index_type = 4


def process(zf, names, car: str, fm4_main=None):
    """-> ({member: bytes}, report) or (None, reason). fm4_main: FM4's original main carbin of the car (fm4_carbin), for the driving lids."""
    key = lambda s: f"media/cars/{car}/{car}{s}.carbin"
    if any(key(s) not in names for s in ("", "_lod0", "_cockpit")):
        return None, "missing _lod0 / _cockpit / main file"
    m, l0, ck = (fc.parse(zf.read(names[key(s)])) for s in ("", "_lod0", "_cockpit"))
    plates = {side: plate_section(l0, side) for side in "lr"}
    if not all(plates.values()):
        return None, "no flat FM4 lid plate (the pod is the lid): left alone"
    rep = []
    # cockpit: plate replaces the rotated pod copy
    _, arr, _ = cv.draw_lists(ck.header)
    for side in "lr":
        wpos, raw, tri = plate_mesh(plates[side])
        pod = next((s for s in ck.sections if s.name.lower() == f"headlight{side}down"), None)
        if pod is None or not pod.lod0.count:
            return None, f"no cockpit headlight{side}down"
        body = next((x for x in pod.subs if x.lod == 0 and x.name == "body"), None)
        if body is None:
            return None, f"cockpit headlight{side}down has no body sub"
        if is_plate(pod, pod.lod0, body, wpos, tri):
            body.uvxf = list(next(x for x in plates[side].subs if x.lod == 0 and x.name == "body").uvxf)
            rep.append(f"cockpit {pod.name}: plate already in (UV transform checked)")
            continue
        first = append_vertices(pod, pod.lod0, wpos, raw)
        set_triangles(body, tri + first)
        body.uvxf = list(next(x for x in plates[side].subs if x.lod == 0 and x.name == "body").uvxf)   # the plate's UV transform
        si, bi = ck.sections.index(pod), pod.subs.index(body)
        for a in arr:
            a[:] = [e for e in a if (e >> 16) != si]
        arr[-1].append((si << 16) | bi)
        rep.append(f"cockpit {pod.name}: plate {len(tri)} tris")
    ck.header = cv.set_draw_lists(ck.header, arr)
    # photo mode: FM4's 'frame' trim under the lid edges showed as blue strips in the gaps (tester, Z06 '02); the plate covers that spot
    boxes = []
    for side in "lr":
        wpos, _, _ = plate_mesh(plates[side])
        lo, hi = wpos.min(0) - 0.015, wpos.max(0) + 0.015
        lo[1], hi[1] = wpos[:, 1].min() - 0.08, wpos[:, 1].max() + 0.03
        boxes.append((lo, hi))
    cut = cut_frame(ck, boxes) + cut_frame(l0, boxes)
    rep.append(f"photo-mode frame trim under the lid edges: {cut} triangles removed")
    _, arr, _ = cv.draw_lists(l0.header)
    ups = {i for i, s in enumerate(l0.sections) if re.fullmatch(r"headlight[lr]up", s.name, re.I)}
    arr = [[e for e in a if (e >> 16) not in ups] for a in arr]
    l0.header = cv.set_draw_lists(l0.header, arr)
    # driving: FM4's own LOD1-5 lid plates (main FM4 carbin, headlight?Down) replace the rotated pod's paint shell, LOD by LOD. The LOD0
    # plate does NOT fit the driving hood (tried 21 Nov 2026: see-through gaps on the Z06, lenses poking through on the XJ220).
    hide_driving = {}
    if fm4_main is not None:
        for side in "lr":
            fsec = next((s for s in fm4_main.sections if s.name.lower() == f"headlight{side}down"), None)
            dn = next((s for s in m.sections if s.name.lower() == f"headlight{side}down"), None)
            if fsec is None or dn is None or not fsec.lod.count or not dn.lod.count:
                rep.append(f"driving {side}: no FM4 LOD1 plate / no driving lid")
                continue
            fpos = cv._world(fsec, fsec.lod)
            fraw = np.frombuffer(cv.transcode_vertices(fsec.lod.data, fsec.lod.count), np.uint8).reshape(-1, 28).copy()
            fbodies = {x.lod: vp._triangles(x) for x in fsec.subs if x.name == "body" and x.lod >= 1}
            fuvxf = {x.lod: list(x.uvxf) for x in fsec.subs if x.name == "body" and x.lod >= 1}
            ours = {x.lod: x for x in dn.subs if x.name == "body" and x.lod >= 1}
            if 1 in fbodies and 1 in ours and is_plate(dn, dn.lod, ours[1], fpos, fbodies[1]):
                rep.append(f"driving {dn.name}: FM4 plate already in")
                continue
            first = append_vertices(dn, dn.lod, fpos, fraw)
            n = 0
            for lod, sub in ours.items():
                src_lod = lod if lod in fbodies else (max(k for k in fbodies if k <= lod) if any(k <= lod for k in fbodies) else min(fbodies))
                set_triangles(sub, fbodies[src_lod] + first)
                sub.uvxf = fuvxf[src_lod]
                n += 1
            # FM4's other lid parts (black rim skirt, frame...) go into our sub-mesh of the same name and LOD, if there is one
            extra = []
            for name in sorted({x.name for x in fsec.subs} - {"body"}):
                fsub = {x.lod: x for x in fsec.subs if x.name == name and x.lod >= 1}
                osub = {x.lod: x for x in dn.subs if x.name == name and x.lod >= 1}
                if not fsub or not osub:
                    extra.append(f"{name}: no matching sub, left out")
                    continue
                for lod, sub in osub.items():
                    src_lod = lod if lod in fsub else min(fsub, key=lambda k: abs(k - lod))
                    set_triangles(sub, vp._triangles(fsub[src_lod]) + first)
                    sub.uvxf = list(fsub[src_lod].uvxf)
                extra.append(f"{name} in")
            rep.append(f"driving {dn.name}: FM4 plate in {n} LODs ({len(fbodies.get(1, []))} tris at LOD1); " + ", ".join(extra))
            # lamp parts of the rotated pod that stick out above the closed plate (XJ220: two lenses) are not drawn
            P1 = fpos[np.unique(fbodies[min(fbodies)])]
            A = np.c_[np.ones(len(P1)), P1[:, 0], P1[:, 2], P1[:, 0] ** 2, P1[:, 0] * P1[:, 2], P1[:, 2] ** 2]
            co, *_ = np.linalg.lstsq(A, P1[:, 1], rcond=None)
            surf = lambda q: np.c_[np.ones(len(q)), q[:, 0], q[:, 2], q[:, 0] ** 2, q[:, 0] * q[:, 2], q[:, 2] ** 2] @ co
            lo, hi = P1.min(0), P1.max(0)
            dpos = cv._world(dn, dn.lod)
            poke = set()
            for x in dn.subs:
                if x.name in {"body"} | {y.name for y in fsec.subs} or x.lod != 1:
                    continue
                t = vp._triangles(x)
                q = dpos[np.unique(t[np.all(t < first, axis=1)])] if len(t) else np.zeros((0, 3))
                inside = (q[:, 0] > lo[0]) & (q[:, 0] < hi[0]) & (q[:, 2] > lo[2]) & (q[:, 2] < hi[2])
                if inside.any() and (q[inside, 1] - surf(q[inside])).max() > 0.004:
                    poke.add(x.name)
            if poke:
                hide_driving[dn.name.lower()] = poke
                rep.append(f"driving {dn.name}: {sorted(poke)} stick out above the closed lid: not drawn")
    if hide_driving:
        _, arr, _ = cv.draw_lists(m.header)
        drop = {(i, j) for i, s in enumerate(m.sections) if s.name.lower() in hide_driving
                for j, x in enumerate(s.subs) if x.name in hide_driving[s.name.lower()]}
        arr = [[e for e in a if (e >> 16, e & 0xFFFF) not in drop] for a in arr]
        m.header = cv.set_draw_lists(m.header, arr)
    for side in ("lr" if DRIVING else ""):
        wpos, raw, tri = plate_mesh(plates[side])
        dn = next((s for s in m.sections if s.name.lower() == f"headlight{side}down"), None)
        if dn is None or not dn.lod.count:
            rep.append(f"driving headlight{side}down missing")
            continue
        bodies = [x for x in dn.subs if x.name == "body" and x.lod >= 1]
        if not bodies:
            continue
        if is_plate(dn, dn.lod, bodies[0], wpos, tri):
            rep.append(f"driving {dn.name}: plate already in")
            continue
        first = append_vertices(dn, dn.lod, wpos, raw)
        for b in bodies:
            set_triangles(b, tri + first)
        rep.append(f"driving {dn.name}: plate in {len(bodies)} LODs")
    updates = {}
    for suffix, obj in (("", m), ("_lod0", l0), ("_cockpit", ck)):
        data = fc.build(obj)
        back = fc.parse(data)                                   # must read back
        updates[names[key(suffix)]] = data
        st = f"media/cars/{car}/stripped_{car}{suffix}.carbin"
        if st in names:
            updates[names[st]] = fc.build(back, stripped=True)
    return updates, "; ".join(rep)


def fm4_main_of(src, car: str):
    """FM4's original main carbin of a car from an fm4_game.FM4GameSource, or None. FM-renamed copies (..FM_..) use the original name."""
    import fm4_carbin as f4
    for media in (car, re.sub(r"(?i)fm(_\d\d)$", r"\1", car)):
        try:
            files = src.car_files(next(c for c in src.cars() if c.lower() == media.lower()))
        except (StopIteration, Exception):
            continue
        data = next((v for k, v in files.items() if k.lower().endswith(f"/{media.lower()}.carbin") or k.lower() == f"{media.lower()}.carbin"), None)
        if data:
            return f4.parse(data)
    return None


def main(package: Path, dest: Path, cars: list[str], fm4_game: Path | None = None, fm4_content=()):
    src = None
    if fm4_game:
        import fm4_game as fg
        src = fg.FM4GameSource(Path(fm4_game), content=[Path(c) for c in fm4_content if Path(c).exists()])
    dest.mkdir(parents=True, exist_ok=True)
    every = cars == ["all"]
    wanted = {c.lower() for c in cars}
    done = 0
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1_lod0\.carbin", k)
                if not mm or (not every and mm.group(1) not in wanted):
                    continue
                if not re.search(rb"headlight[LR][Uu][Pp]", zf.read(names[k])):
                    continue
                fm4 = fm4_main_of(src, mm.group(1)) if src is not None and plate_section(fc.parse(zf.read(names[k])), "l") is not None else None
                up, rep = process(zf, names, mm.group(1), fm4)
                print(f"{mm.group(1):28} {rep}", flush=True)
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
    ap.add_argument("--fm4-game", type=Path, default=None, help="FM4 disc folder: the driving lids get FM4's own LOD1-5 plates")
    ap.add_argument("--fm4-content", action="append", default=[], help="FM4 content folder(s), repeatable")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.fm4_game, a.fm4_content)
