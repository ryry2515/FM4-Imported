"""Measure a pop-up headlight's real hinge from FM4's closed ('down') and open ('up') lid models: the rotation
about a lateral axis (game x) that carries the closed lid onto the open one."""
import re
import numpy as np
from scipy.spatial import cKDTree
import fh1_carbin as fc
import fm4_to_fh1 as cv


def _tris(sub):
    if sub.index_type == 6:
        return fc.strip_to_list(sub.indices, 0xFFFF if sub.index_size == 2 else 0x00FFFFFF)
    return np.asarray(sub.indices).reshape(-1, 3)


def lid_points(car, name, lod=0):
    """Surface samples of one lid section (all materials), in car space."""
    for s in car.sections:
        if s.name.lower() == name.lower():
            pool = s.lod0 if lod == 0 else s.lod
            if not pool.count:
                return None
            p = cv._world(s, pool)
            pts = []
            for sub in s.subs:
                if sub.lod != lod:
                    continue
                t = _tris(sub)
                t = t[np.all(t < len(p), axis=1)]
                if len(t):
                    tri = p[t]
                    pts.append(tri.reshape(-1, 3)); pts.append(tri.mean(1))
            return np.vstack(pts) if pts else None
    return None


def _rot_x(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def hinge(down: np.ndarray, up: np.ndarray):
    """-> (angle rad about +x, pivot (y, z), rms error m). up ~= R(down - p) + p. Coarse-to-fine angle search;
    the pivot for each angle follows from the centroids."""
    rng = np.random.default_rng(0)
    if len(down) > 1500:
        down = down[rng.choice(len(down), 1500, replace=False)]
    tree = cKDTree(up)
    dc, uc = down.mean(0), up.mean(0)

    def err(deg):
        R = _rot_x(np.radians(deg))
        A = (np.eye(3) - R)[1:, 1:]
        if abs(np.linalg.det(A)) < 1e-6:
            return None
        p = np.linalg.solve(A, (uc - R @ dc)[1:])
        piv = np.array([0, p[0], p[1]])
        moved = (down - piv) @ R.T + piv
        moved[:, 0] += uc[0] - dc[0]
        d, _ = tree.query(moved)
        return float(np.sqrt(np.mean(np.minimum(d, 0.05) ** 2))), p

    best = None
    for lo, hi, step in ((-130, 130, 2.0), (None, None, 0.25), (None, None, 0.05)):
        if lo is None:
            lo, hi = best[0] - step * 8, best[0] + step * 8
        for deg in np.arange(lo, hi + step / 2, step):
            r = err(deg)
            if r and (best is None or r[0] < best[2]):
                best = (deg, r[1], r[0])
    return np.radians(best[0]), best[1], best[2]


def measure(lod0_bytes: bytes):
    car = fc.parse(lod0_bytes)
    out = {}
    for side in "LR":
        d, u = lid_points(car, f"headlight{side}down"), lid_points(car, f"headlight{side}up")
        if d is None or u is None:
            return None
        a, p, e = hinge(d, u)
        out[side] = {"angle": a, "pivot": (float(np.mean(d[:, 0])), float(p[0]), float(p[1])), "rms": e}
    return out


# ---------------------------------------------------------------- per-car Granny skeleton + animation
import struct
from scipy.spatial.transform import Rotation as _Rot
import gr2
import gr2_curves

UNITS = 20.0          # the cars' .max scenes: 20 units per metre, z up, +y forward


GAME_TO_MAX = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])    # same mapping as _to_max, as a matrix


def _to_max(p):
    x, y, z = p
    return np.array([x * UNITS, -z * UNITS, y * UNITS])


def _mat(t, q):
    m = np.eye(4)
    m[:3, :3] = _Rot.from_quat(q).as_matrix()
    m[:3, 3] = t
    return m


def _put_inv(g, at, world):
    inv = np.linalg.inv(world)
    struct.pack_into("<16f", g.data, at, *inv.T.ravel())        # Granny: row-vector layout (translation last row)


def _encode_quat(q):
    """-> three u16 (D4nK16uC15u with every scale/offset slot at table entry 0)."""
    q = np.asarray(q, np.float64)
    s1 = int(np.argmax(np.abs(q)))
    if q[s1] < 0:
        pass                       # sign of the dropped component goes in a's top bit
    scale, off = 1.4142135 / 32767, -0.70710677
    s2, s3, s4 = (s1 + 1) & 3, (s1 + 2) & 3, (s1 + 3) & 3
    code = [int(np.clip(round((q[s] - off) / scale), 0, 32767)) for s in (s2, s3, s4)]
    a, b, c = code
    if q[s1] < 0:
        a |= 0x8000
    if s1 & 2:
        b |= 0x8000
    if s1 & 1:
        c |= 0x8000
    return a, b, c


def retarget(skel_raw: bytes, anim_raw: bytes, hinges: dict) -> tuple[bytes, bytes]:
    """hinges: {'L': (angle rad about +x, pivot (x, y, z) in car space), 'R': ...} -> new skeleton, animation."""
    sk = gr2.read(skel_raw)
    bones = sk.root()["Skeletons"][1][0]["Bones"][1]
    names = [b["Name"][1] for b in bones]
    root_t = np.array(bones[0]["Transform"][1]["t"])
    worlds = [None] * len(bones)
    local_t = {}
    for i, b in enumerate(bones):
        tr = b["Transform"][1]
        t, q = np.array(tr["t"]), tr["q"]
        side = next((s for s in "LR" if names[i].lower().startswith(f"hinge_headlight{s.lower()}")), None)
        if side in hinges:
            t = _to_max(hinges[side][1]) - root_t
            local_t[side] = t
            struct.pack_into("<3f", sk.data, b["Transform"][0] + 4, *t)
        parent = b["ParentIndex"][1]
        worlds[i] = (worlds[parent] if parent >= 0 else np.eye(4)) @ _mat(t, q)
        _put_inv(sk, b["InverseWorldTransform"][0], worlds[i])

    an = gr2.read(anim_raw)
    tg = an.root()["Animations"][1][0]["TrackGroups"][1][0]
    for tt in tg["TransformTracks"][1]:
        nm = tt["Name"][1].lower()
        side = next((s for s in "LR" if nm.startswith(f"hinge_headlight{s.lower()}")), None)
        if side not in hinges:
            continue
        angle = hinges[side][0]
        axis_max = GAME_TO_MAX @ np.asarray(hinges[side][2] if len(hinges[side]) > 2 else (1.0, 0.0, 0.0))
        pc = tt["PositionCurve"][1]["CurveData"][1]
        struct.pack_into("<3f", an.data, pc["ControlOffsets"][0], *local_t[side])
        struct.pack_into("<3f", an.data, pc["ControlScales"][0], 0.0, 0.0, 0.0)   # no Countach wobble
        oc = tt["OrientationCurve"][1]["CurveData"][1]
        knots, quats = gr2_curves.decode(oc)
        qb = _Rot.from_quat(quats[0])
        swing = [(_Rot.from_quat(q) * qb.inv()).as_rotvec()[0] for q in quats]   # Countach angle about +x
        peak = max(swing, key=abs)
        kc = oc["KnotsControls"][1]
        n = len(knots)
        struct.pack_into("<H", an.data, oc["ScaleOffsetTableEntries"][0], 0)
        for i, sw in enumerate(swing):
            q = (_Rot.from_rotvec(axis_max * (angle * sw / peak)) * qb).as_quat()
            for j, v in enumerate(_encode_quat(q)):
                struct.pack_into("<H", an.data, kc[n + i * 3 + j]["UInt16"][0], v)
    return sk.build(), an.build()


def rotate_section(sec, angle: float, pivot, axis=None) -> None:
    """Rotate one carbin section's vertices (positions and tangent frames) by `angle` about `axis` (default: the
    lateral axis) through `pivot`, in every vertex pool it has; the section's bounds are refitted around its
    offset."""
    qR = _Rot.from_rotvec(np.asarray(axis, np.float64) * angle) if axis is not None else _Rot.from_matrix(_rot_x(angle))
    R = qR.as_matrix()
    piv = np.asarray(pivot, np.float64)
    o = np.asarray(sec.offset, np.float64)
    pools = [p for p in (sec.lod, sec.lod0) if p.count]
    moved = []
    for pool in pools:
        P = cv._world(sec, pool)
        P = (P - piv) @ R.T + piv
        if axis is None:
            P[:, 0] = cv._world(sec, pool)[:, 0]             # lateral axis: x unchanged
        moved.append(P)
    bmax = np.maximum(np.abs(np.vstack(moved) - o).max(0), 1e-3) * 1.0005
    for pool, P in zip(pools, moved):
        v = pool.vertices().copy()
        v[:, :8] = cv._encode_pos(P, sec.offset, bmax)
        q = np.ascontiguousarray(v[:, 16:24]).view(">i2").reshape(-1, 4).astype(np.float64) / 32767
        ok = np.linalg.norm(q, axis=1) > 0.5
        if ok.any():
            nq = (qR * _Rot.from_quat(q[ok])).as_quat()
            flip = np.sign(nq[:, 3]) != np.sign(q[ok, 3])           # keep w's sign: it carries the handedness
            nq[flip] *= -1
            q[ok] = nq
        v[:, 16:24] = np.round(np.clip(q, -1, 1) * 32767).astype(">i2").view(np.uint8).reshape(-1, 8)
        pool.data = v.tobytes()
    sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw


def _section_points(car, name, mats=None, labels=False):
    for sec in car.sections:
        if sec.name.lower() == name.lower():
            if not sec.lod0.count:
                return (None, None) if labels else None
            p = cv._world(sec, sec.lod0)
            out, lab = [], []
            for sub in sec.subs:
                if sub.lod != 0 or (mats and sub.name.lower() not in mats):
                    continue
                t = _tris(sub)
                t = t[np.all(t < len(p), axis=1)]
                if len(t):
                    chunk = np.vstack([p[t].reshape(-1, 3), p[t].mean(1)])
                    out.append(chunk); lab += [sub.name.lower()] * len(chunk)
            if not out:
                return (None, None) if labels else None
            return (np.vstack(out), np.array(lab)) if labels else np.vstack(out)
    return (None, None) if labels else None


def hinge_icp(down, dlab, up, ulab):
    """Rotation about +x around a pivot on or next to the closed lid (a real hinge), searched coarse to fine:
    the closed part only has to land on the open part (lid-only closed parts: 914, NSX ...), material to
    material, so a flat lid can't match the lamp face. -> (angle rad, pivot (y, z), rms m)"""
    rng = np.random.default_rng(0)
    if len(down) > 600:
        k = rng.choice(len(down), 600, replace=False)
        down, dlab = down[k], dlab[k]
    # paint must land on paint (that is what tells the lid from the lamp face); trim etc. on any surface
    alltree = cKDTree(up)
    body = dlab == "body"
    groups = [(np.flatnonzero(~body), alltree)]
    if body.any() and (ulab == "body").any():
        groups.append((np.flatnonzero(body), cKDTree(up[ulab == "body"])))
    else:
        groups = [(np.arange(len(down)), alltree)]
    lo, hi = down.min(0) - 0.06, down.max(0) + 0.06

    def err(deg, py, pz):
        R = _rot_x(np.radians(deg))
        piv = np.array([0.0, py, pz])
        m = (down - piv) @ R.T + piv
        tot = 0.0
        for idx, tree in groups:
            d, _ = tree.query(m[idx])
            tot += float(np.sum(np.minimum(d, 0.05) ** 2))
        return np.sqrt(tot / len(down))

    def search(degs, ys, zs):
        """err() over the whole grid, one KD-tree query per angle instead of one per cell (same values, same order)."""
        ys, zs = np.asarray(ys, float), np.asarray(zs, float)
        gy, gz = np.meshgrid(ys, zs, indexing="ij")
        piv = np.stack([np.zeros(gy.size), gy.ravel(), gz.ravel()], axis=1)          # (K, 3), y-major like the loops
        out = []
        for a in degs:
            R = _rot_x(np.radians(a))
            m = (down[None, :, :] - piv[:, None, :]) @ R.T + piv[:, None, :]          # (K, N, 3)
            tot = np.zeros(len(piv))
            for idx, tree in groups:
                d, _ = tree.query(m[:, idx, :].reshape(-1, 3))
                tot += np.sum(np.minimum(d.reshape(len(piv), len(idx)), 0.05) ** 2, axis=1)
            e = np.sqrt(tot / len(down))
            out += [(float(e[k]), a, float(piv[k, 1]), float(piv[k, 2])) for k in range(len(piv))]
        return sorted(out, key=lambda r: r[0])

    coarse = search([a for a in np.arange(-125, 126, 5) if abs(a) >= 5],
                    np.arange(lo[1], hi[1] + 1e-9, 0.02), np.arange(lo[2], hi[2] + 1e-9, 0.02))

    def refine(c):
        best = c
        for da, dp in ((2.5, 0.01), (1.0, 0.004), (0.25, 0.0015)):
            _, a0, y0, z0 = best
            r = search(np.arange(a0 - 2 * da, a0 + 2 * da + 1e-9, da), np.arange(y0 - 2 * dp, y0 + 2 * dp + 1e-9, dp),
                       np.arange(z0 - 2 * dp, z0 + 2 * dp + 1e-9, dp))[0]
            if r[0] < best[0]:
                best = r
        return best

    out = []
    for c in (next(c for c in coarse if c[1] > 0), next(c for c in coarse if c[1] < 0)):
        e, deg, py, pz = refine(c)
        out.append((np.radians(deg), np.array([py, pz]), e))
    return out                                   # [best opening front edge up, best the other way]


GOOD_FIT = 0.015      # m rms: closed lid -> open lid after the fitted hinge


def measure_robust(lod0_bytes: bytes):
    """Reuse geometry fitting only when the input, fitting code and libraries match."""
    import hashlib
    import json
    import os
    import tempfile
    from pathlib import Path
    import scipy

    cache_root = os.environ.get('FH_PKG_CACHE')
    if not cache_root:
        return _measure_robust(lod0_bytes)
    h = hashlib.sha256(lod0_bytes)
    for module in (__file__, fc.__file__, cv.__file__):
        h.update(Path(module).read_bytes())
    h.update((np.__version__ + scipy.__version__).encode())
    path = Path(cache_root) / 'popup_hinges' / (h.hexdigest() + '.json')
    try:
        result = json.loads(path.read_text())
        # A digest also detects accidental edits to the cached result.
        if result['digest'] == hashlib.sha256(result['data'].encode()).hexdigest():
            hinges, rms = json.loads(result['data'])
            return hinges, rms
    except (OSError, ValueError, KeyError, TypeError):
        pass
    hinges, rms = _measure_robust(lod0_bytes)
    payload = json.dumps([hinges, rms])
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
            temp = Path(f.name)
            json.dump({'data': payload, 'digest': hashlib.sha256(payload.encode()).hexdigest()}, f)
        os.replace(temp, path)
    except OSError:
        pass
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
    return hinges, rms


def _measure_robust(lod0_bytes: bytes):
    """Hinge per side: the exact rigid fit when FM4's closed and open lids are the same part, else a pivot search
    of the closed part onto the open one. Pop-ups open front edge up; the reverse answer (a flat lid lying on
    the lamp face, the 914) only wins when it fits twice as well. -> ({side: (angle, pivot)}, worst rms)"""
    car = fc.parse(lod0_bytes)
    out, worst = {}, 0.0
    for side in "LR":
        d, dl = _section_points(car, f"headlight{side}down", labels=True)
        u, ul = _section_points(car, f"headlight{side}up", labels=True)
        if d is None or u is None:
            return None, None
        cands = [hinge(d, u)]
        if cands[0][2] > 0.004:             # not one rigid part: the closed lid is only the cover
            cands += hinge_icp(d, dl, u, ul)
        pos = min((c for c in cands if c[0] > 0), key=lambda c: c[2], default=None)
        neg = min((c for c in cands if c[0] < 0), key=lambda c: c[2], default=None)
        a, p, e = neg if pos is None or (neg is not None and neg[2] < 0.5 * pos[2]) else pos
        out[side] = (a, (float(np.mean(u[:, 0])), float(p[0]), float(p[1])))
        worst = max(worst, e)
    if worst > GOOD_FIT:                    # no sideways hinge fits (2002 Trans Am: 19 mm): try a tilted axis
        tilted = _tilted_hinges(car)
        if tilted:
            return tilted
    return (out if worst <= GOOD_FIT else None), worst


def fit_rigid_hinge(closed: np.ndarray, opened: np.ndarray) -> dict:
    """Best rigid motion of corresponding points `closed` -> `opened` as a rotation about an arbitrary axis
    ({'angle_rad', 'axis', 'pivot', 'axis_slide_m', 'rms_m', 'max_m'}); ValueError when it isn't a hinge (sliding
    or a poor fit). A pure hinge leaves out a few mm of axial slide, reported in axis_slide_m."""
    a, b = np.asarray(closed, float), np.asarray(opened, float)
    if a.ndim != 2 or a.shape != b.shape or a.shape[1] != 3 or len(a) < 4:
        raise ValueError("need matching Nx3 point arrays")
    if not (np.isfinite(a).all() and np.isfinite(b).all()):
        raise ValueError("nonfinite points")
    ca, cb = a.mean(0), b.mean(0)
    if np.linalg.matrix_rank(a - ca) < 2 or np.linalg.matrix_rank(b - cb) < 2:
        raise ValueError("degenerate surfaces")
    left, _, right = np.linalg.svd((a - ca).T @ (b - cb))
    proper = np.eye(3)
    proper[2, 2] = np.linalg.det(right.T @ left.T)
    rotation = right.T @ proper @ left.T
    vector = _Rot.from_matrix(rotation).as_rotvec()
    angle = float(np.linalg.norm(vector))
    if angle < 0.01:
        raise ValueError("rotation too small to recover a stable hinge")
    translation = cb - rotation @ ca
    pivot = np.linalg.lstsq(np.eye(3) - rotation, translation, rcond=None)[0]
    slide = float(np.linalg.norm((np.eye(3) - rotation) @ pivot - translation))
    moved = (a - pivot) @ rotation.T + pivot
    err = np.linalg.norm(moved - b, axis=1)
    pose = {"angle_rad": angle, "axis": (vector / angle).tolist(), "pivot": pivot.tolist(), "axis_slide_m": slide,
            "rms_m": float(np.sqrt(np.mean(err ** 2))), "max_m": float(err.max())}
    if slide > 0.005 or pose["rms_m"] > 0.005 or pose["max_m"] > 0.015:
        raise ValueError("geometry does not support a hinge within tolerance")
    return pose


def _tilted_hinges(car):
    """({side: (angle, pivot, axis)}, worst rms) when each side's closed and open lid are the same mesh (same
    vertex order, sub-meshes and indices) and one tilted rotation maps one onto the other; else None."""
    out, worst = {}, 0.0
    for side in "LR":
        sec = {}
        for kind in ("down", "up"):
            sec[kind] = next((s for s in car.sections if s.name.lower() == f"headlight{side.lower()}{kind}"), None)
        d, u = sec["down"], sec["up"]
        if d is None or u is None or not d.lod0.count or d.lod0.count != u.lod0.count or len(d.subs) != len(u.subs):
            return None
        if any((x.name, x.lod, x.index_type) != (y.name, y.lod, y.index_type) or not np.array_equal(x.indices, y.indices)
               for x, y in zip(d.subs, u.subs)):
            return None
        try:
            pose = fit_rigid_hinge(cv._world(d, d.lod0), cv._world(u, u.lod0))
        except ValueError:
            return None
        out[side] = (pose["angle_rad"], tuple(pose["pivot"]), tuple(pose["axis"]))
        worst = max(worst, pose["rms_m"])
    return out, worst
