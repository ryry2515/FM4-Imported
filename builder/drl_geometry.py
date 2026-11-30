"""Transfer native FH1 DRL materials only when the original surfaces match.

References come from the user's FH1 files. A badge or a model year never enables
a DRL by itself: both sides must match the native surface within millimetres.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

import fh1_carbin as fc
import fh1_sources as sources
import fm4_to_fh1 as cv

_REFERENCES = {}
_MATCHES = {}
LIGHT_MATERIALS = {"textured_reflector", "chrome", "chrome_2", "head_light", "head_light2",
                   "detail_glass_clear", "plastic", "plastic2"}


def triangles(sub):
    if sub.index_type == 6:
        return fc.strip_to_list(sub.indices, 0xFFFF if sub.index_size == 2 else 0x00FFFFFF)
    return np.asarray(sub.indices).reshape(-1, 3)


def _lighting_sections(car):
    return [(i, s) for i, s in enumerate(car.sections)
            if re.match(r"headlight[lr]", s.name, re.I) or s.name.lower() in {"body", "bumperfa"}]


def _cloud(car, lod, materials):
    out = []
    for _, section in _lighting_sections(car):
        pool = section.lod0 if lod == 0 else section.lod
        if not pool.count:
            continue
        points = cv._world(section, pool)
        for sub in section.subs:
            if sub.lod != lod or not materials(sub.name.lower()):
                continue
            t = triangles(sub)
            t = t[np.all(t < len(points), axis=1)]
            if not len(t):
                continue
            p = points[t]
            p = p[p.mean(1)[:, 2] < -0.2]
            if len(p):
                out.append(p)
    return np.vstack(out) if out else np.empty((0, 3, 3))


def _samples(t):
    # Include vertices, edge midpoints and interior points. This handles the
    # different tessellations of the same lamp surface in the two games.
    bary = []
    for a in range(5):
        for b in range(5 - a):
            bary.append((a / 4, b / 4, (4 - a - b) / 4))
    return np.einsum("sk,tkc->tsc", np.asarray(bary), t).reshape(-1, 3)


def led_reference(data: bytes):
    """Locate modeled white LED arrays without turning projector internals on.

    Require at least four separate small bulb caps on each side, spread outside
    the large projector lenses. Pop-up assemblies are excluded. These are the
    original emissive surfaces, rather than a silhouette projected onto trim.
    """
    car = fc.parse(data)
    if any(re.search(r"headlight[lr](up|down)", s.name, re.I) for s in car.sections):
        return None
    components = {-1: [], 1: []}
    large = {-1: [], 1: []}
    for _, section in _lighting_sections(car):
        if not section.lod0.count:
            continue
        points = cv._world(section, section.lod0)
        for sub in section.subs:
            if sub.lod != 0 or sub.name.lower() not in {"head_light", "head_light2"}:
                continue
            tt = triangles(sub)
            tt = tt[np.all(tt < len(points), axis=1)]
            parent = np.arange(len(points))

            def root(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return int(i)

            for a, b, c in tt:
                parent[root(b)] = root(a)
                parent[root(c)] = root(a)
            groups = {}
            for i, t in enumerate(tt):
                groups.setdefault(root(int(t[0])), []).append(i)
            for indices in groups.values():
                xyz = points[tt[indices]]
                p = xyz.reshape(-1, 3)
                lo, hi = p.min(0), p.max(0)
                centre = (lo + hi) / 2
                if centre[2] > -0.5 or abs(centre[0]) < 0.15:
                    continue
                side = -1 if centre[0] < 0 else 1
                extent = hi - lo
                if max(extent[:2]) >= 0.04 and min(extent[:2]) > 0.025:
                    large[side].append((lo, hi))
                if 0.003 < extent.max() < 0.035:
                    components[side].append((centre, xyz))
    sides = {}
    for side in (-1, 1):
        candidates = [(centre, xyz) for centre, xyz in components[side]
                      if not any(np.all(centre[:2] >= lo[:2] - 0.003) and
                                 np.all(centre[:2] <= hi[:2] + 0.003) for lo, hi in large[side])]
        if not large[side] or len(candidates) < 4:
            return None
        distinct = []
        for centre, _ in candidates:
            if not any(np.linalg.norm(centre - p) < 0.008 for p in distinct):
                distinct.append(centre)
        if len(distinct) < 4 or np.ptp(np.asarray(distinct)[:, :2], axis=0).max() < 0.04:
            return None
        sides[side] = np.vstack([xyz for _, xyz in candidates])
    return "original modeled LED array", sides


def references(base, brand):
    cache_key = (id(base), brand)
    if cache_key in _REFERENCES:
        return _REFERENCES[cache_key]
    refs = []
    for path in base.car_media_names():
        name = Path(path).stem
        if not name.lower().startswith(brand.lower() + "_"):
            continue
        archive = base.zip(path)
        members = {n.lower(): n for n in archive.namelist()}
        member = members.get(name.lower() + ".carbin")
        if member is None:
            continue
        car = fc.parse(sources.zread(archive, member))
        drl = _cloud(car, 1, lambda m: m.startswith("drl") and "white" in m)
        bulb = _cloud(car, 1, lambda m: m in {"head_light", "xenonhead", "hidhead", "halogenhead"})
        if not len(drl) or not len(bulb):
            continue
        sides = {}
        for side in (-1, 1):
            dt = drl[np.sign(drl.mean(1)[:, 0]) == side]
            bt = bulb[np.sign(bulb.mean(1)[:, 0]) == side]
            if len(dt) < 4 or not len(bt):
                break
            anchor = (bt.reshape(-1, 3).min(0) + bt.reshape(-1, 3).max(0)) / 2
            sides[side] = (dt, anchor)
        if len(sides) == 2:
            refs.append((name, sides))
    _REFERENCES[cache_key] = refs
    return refs


def match_reference(data: bytes, media: str, base):
    cache_key = (id(base), media.lower())
    if cache_key in _MATCHES:
        return _MATCHES[cache_key]
    car = fc.parse(data)
    targets = _cloud(car, 0, lambda m: m in LIGHT_MATERIALS)
    bulbs = _cloud(car, 0, lambda m: m in {"head_light", "head_light2"})
    if not len(targets) or not len(bulbs):
        _MATCHES[cache_key] = None
        return None
    best = None
    for name, sides in references(base, media.split("_", 1)[0]):
        fitted = {}
        scores = []
        for side in (-1, 1):
            target = targets[np.sign(targets.mean(1)[:, 0]) == side]
            bulb = bulbs[np.sign(bulbs.mean(1)[:, 0]) == side]
            if not len(target) or not len(bulb):
                break
            reference, anchor = sides[side]
            sample = _samples(reference)
            target_samples = _samples(target)
            # Estimate origin translation from matching surface XY, not the
            # bulb-cloud midpoint: the games can label different bulb pieces.
            xy_distance, nearest = cKDTree(target_samples[:, :2]).query(sample[:, :2])
            if float((xy_distance < 0.004).mean()) < 0.92:
                break
            shift = np.median(target_samples[nearest] - sample, axis=0)
            if np.linalg.norm(shift[:2]) > 0.004:
                break
            sample = sample + shift
            surface_tree = cKDTree(target_samples)
            distance, _ = surface_tree.query(sample)
            coverage = float((distance < 0.004).mean())
            if coverage < 0.92:
                break
            fitted[side] = reference + shift
            scores.append(coverage)
        if len(fitted) == 2 and (best is None or min(scores) > best[0]):
            best = (min(scores), name, fitted)
    result = (best[1], best[2]) if best else None
    _MATCHES[cache_key] = result
    return result


# DRL colour: FH1's own glow materials - "drlwhite" (LED white, default) or "slorange" (FH1's amber sidelight glow,
# like halogen angel eyes). Set FH1_DRL_COLOR=amber for the amber option.
import os as _os
DRL_MATERIAL = {"white": "drlwhite", "amber": "slorange"}.get(_os.environ.get("FH1_DRL_COLOR", "white").lower(), "drlwhite")


def apply(data: bytes, reference) -> tuple[bytes, int]:
    if reference is None:
        return data, 0
    donor, sides = reference
    tree = cKDTree(np.vstack([_samples(t) for t in sides.values()]))
    car = fc.parse(data)
    additions = {}
    changed = 0
    for si, section in _lighting_sections(car):
        for bi, sub in enumerate(list(section.subs)):
            if sub.name.lower() not in LIGHT_MATERIALS:
                continue
            pool = section.lod0 if sub.lod == 0 else section.lod
            if not pool.count:
                continue
            p = cv._world(section, pool)
            tt = triangles(sub)
            if not len(tt) or np.any(tt >= len(p)):
                continue
            xyz = p[tt]
            # All vertices and the face centre must lie on the confirmed DRL.
            checks = np.concatenate((xyz, xyz.mean(1)[:, None, :]), axis=1)
            distance, _ = tree.query(checks.reshape(-1, 3))
            dist = distance.reshape(-1, 4)
            selected = np.all(dist < 0.004, axis=1)
            if not selected.any():
                continue
            # The strict match leaves gaps where FM4's ring is shaped a little differently from the reference (the
            # M5's ring was cut off on one side): grow from the matched faces through faces that share a vertex
            # and stay within 2 cm of the reference - the rest of the same ring, never unconnected trim.
            near = np.all(dist < 0.02, axis=1)
            by_vertex = {}
            for fi, tri in enumerate(tt):
                for v in tri:
                    by_vertex.setdefault(int(v), []).append(fi)
            stack = list(np.flatnonzero(selected))
            while stack:
                fi = stack.pop()
                for v in tt[fi]:
                    for nb in by_vertex[int(v)]:
                        if near[nb] and not selected[nb]:
                            selected[nb] = True
                            stack.append(nb)
            drl = copy.deepcopy(sub)
            drl.name = DRL_MATERIAL
            drl.index_type = sub.index_type = 4
            drl.index_size = sub.index_size = 4
            drl.indices = tt[selected].ravel().astype(np.uint32)
            sub.indices = tt[~selected].ravel().astype(np.uint32)
            additions[(si << 16) | bi] = (si << 16) | len(section.subs)
            section.subs.append(drl)
            changed += int(selected.sum())
    if not changed:
        return data, 0
    _, arrays, _ = cv.draw_lists(car.header)
    car.header = cv.set_draw_lists(car.header, [
        [v for e in array for v in ([e, additions[e]] if e in additions else [e])]
        for array in arrays])
    return fc.build(car), changed
