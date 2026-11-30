"""Hood-exit exhaust as a buyable hood upgrade (first car: Ford Focus ST '06, after the tester's big-turbo Focus photos, 21-22 Nov 2026).

FH1 sells extra hoods through List_UpgradeCarBodyHood (Level 1, IsStock 0, Sequence 1 = the model section `hoodb`; stock = `hooda`,
Sequence 0), the same way the imported Aston DB4 GT's second hood works. This step:
  model     adds `hoodb` to the driving model (LOD1-4) and the cockpit file (photo mode / cockpit view): a copy of `hooda` plus two open
            pipes standing 2 cm proud of the hood in a dark cut-out, with a flat metal plate around them (sub-mesh 'chrome', taking its
            UV from the car's own exhaust chrome so it renders as metal)
  rear      replaces the two small stock exhaust tips (exhaustLa/Ra) by ONE big round exit ("Japanese exit"), in the driving model and
            in the _lod0 file; the sections stay, so the emitters' side flags keep their parts
  flames    moves the backfire emitters to the pipe tops, and upgrades CarAttribs.xml (FM4 v15 -> v17 with the Countach donor's <General>
            and <DamageScrape>, the same way add_popup_lights does) with OverrideBackireDirection=1, BackirePitch=pi/2 so the flames
            shoot straight up; emitter COUNT and side flags never change (that crashed FH1)
  database  one List_UpgradeCarBodyHood row (Level 1, Sequence 1, ManufacturerId 492 = Ford, as FH1's own Ford hoods) in the package's
            merge database, patch/ and patth/

python hood_exit.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--car for_focusst_06]
Writes the changed archive(s) and database file(s) into NEW_OUTPUT_FOLDER. Run it on a package that does not have the hood yet.
"""
from __future__ import annotations

import argparse
import os
import copy
import random
import re
import shutil
import sqlite3
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np
from scipy.spatial import ConvexHull
from scipy.spatial.transform import Rotation as R

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp

# per car, FH1 car space (-x = left, -z = front, +z = rear)
CARS = {
    "for_focusst_06": {
        "pipes": [(-0.37, -1.38, 0.050, 0.022),      # turbo downpipe dump, ~100 mm, 22 mm proud of the hood
                  (-0.455, -1.30, 0.0325, 0.018)],   # wastegate screamer pipe, ~65 mm
        "plate": 0.026,                               # two round flanges, 26 mm wide, one around each pipe (a figure 8)
        "rear": {"x": 0.435, "y": 0.12, "z_out": 2.15, "can_len": 0.40, "yaw": 0.0, "pitch": 14.0, "slash": 0.0},     # the titanium Japanese exit, right side: open end 11 cm past the bumper
        "price": 1500, "mass": -2.0, "manufacturer": 492,    # 492 = Ford (FH1's own Ford hood rows)
        "flame_pitch": float(os.environ.get("FLAME_PITCH", 1.570796)),      # env FLAME_PITCH=0.75 tilts the car-wide flame direction back-and-up
    },
}
SEG = 28
WALL = 0.003
BELOW = 0.12
EXHAUST_ENTRY = 0x8C
REAR_FLAME = bool(os.environ.get("REAR_FLAME"))      # env REAR_FLAME=1 builds the 2nd flame at the rear exit; env OVERRIDE_OFF=1 turns the car-wide direction override off
OVERRIDE_ON = os.environ.get("OVERRIDE_OFF") is None
_UNUSED = False             # True = second flame at the rear exit (only possible with the car-wide override OFF, which turns the hood flame sideways)


# ---------------------------------------------------------------- geometry
def hood_surface(sec, pool, lods):
    """-> f(x, z) = highest hood 'body' surface there (None outside)."""
    pos = cv._world(sec, pool)
    tris = []
    for sub in sec.subs:
        if sub.lod in lods and sub.name == "body":
            t = vp._triangles(sub)
            tris.append(pos[t[np.all(t < len(pos), axis=1)]])
    T = np.concatenate(tris)

    def f(x, z):
        a, b, c = T[:, 0], T[:, 1], T[:, 2]
        d = (b[:, 2] - c[:, 2]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 2] - c[:, 2])
        ok = np.abs(d) > 1e-12
        l1 = np.where(ok, ((b[:, 2] - c[:, 2]) * (x - c[:, 0]) + (c[:, 0] - b[:, 0]) * (z - c[:, 2])) / np.where(ok, d, 1), -1)
        l2 = np.where(ok, ((c[:, 2] - a[:, 2]) * (x - c[:, 0]) + (a[:, 0] - c[:, 0]) * (z - c[:, 2])) / np.where(ok, d, 1), -1)
        l3 = 1 - l1 - l2
        inside = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
        if not inside.any():
            return None
        y = l1 * a[:, 1] + l2 * b[:, 1] + l3 * c[:, 1]
        return float(y[inside].max())
    return f


def frame_quat(n, t):
    """Lighting frame (first axis = normal, second = tangent) as the carbin's SNORM16 quaternion bytes."""
    n = n / np.linalg.norm(n)
    t = t - n * n.dot(t)
    t = t / np.linalg.norm(t)
    b = np.cross(n, t)
    q = R.from_matrix(np.column_stack([n, t, b])).as_quat()
    return np.round(np.clip(q, -1, 1) * 32767).astype(">i2").view(np.uint8)


class Mesh:
    def __init__(self):
        self.P, self.N, self.T, self.F = [], [], [], []

    def v(self, p, n, t):
        self.P.append(np.asarray(p, float)); self.N.append(np.asarray(n, float)); self.T.append(np.asarray(t, float))
        return len(self.P) - 1

    def tri(self, a, b, c):
        self.F.append((a, b, c))

    def done(self):
        F = np.array(self.F)
        return (np.array(self.P), np.array(self.N), np.array(self.T), np.vstack([F, F[:, ::-1]]))    # double-sided: culling order unknown


def ray_hull(poly, c, ang):
    """Distance from c along angle to the boundary of the convex polygon poly (N x 2)."""
    d = np.array([np.cos(ang), np.sin(ang)])
    best = None
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        e = b - a
        den = d[0] * e[1] - d[1] * e[0]
        if abs(den) < 1e-12:
            continue
        w = a - c
        t = (w[0] * e[1] - w[1] * e[0]) / den
        s = (w[0] * d[1] - w[1] * d[0]) / den
        if t > 0 and -1e-9 <= s <= 1 + 1e-9:
            best = t if best is None else min(best, t)
    return best


def hull_of(pipes, margin):
    pts = []
    for x, z, r, _ in pipes:
        for a in np.linspace(0, 2 * np.pi, 48, endpoint=False):
            pts.append((x + (r + margin) * np.cos(a), z + (r + margin) * np.sin(a)))
    pts = np.array(pts)
    return pts[ConvexHull(pts).vertices]


def hood_parts(pipes, plate, surf):
    """-> {'chrome': mesh arrays, 'black': mesh arrays}: the pipes, the plate around them, the dark cut-out."""
    ch, bk = Mesh(), Mesh()
    up = np.array([0.0, 1.0, 0.0])
    for x, z, r, h in pipes:
        y0 = surf(x, z)
        # the rim is flat and sits 8 mm above the HIGHEST hood point under the pipe wall, so the sloping hood never cuts into the pipe
        hi = max((surf(x + r * np.cos(a), z + r * np.sin(a)) or y0) for a in np.linspace(0, 2 * np.pi, 16, endpoint=False))
        top, bot = max(hi, y0) + 0.008, y0 - BELOW
        ang = np.linspace(0, 2 * np.pi, SEG, endpoint=False)
        for k, a in enumerate(ang):
            a2 = ang[(k + 1) % SEG]
            for rr, sign in ((r, 1.0), (r - WALL, -1.0)):
                q = []; M = ch if sign > 0 else bk
                for aa in (a, a2):
                    d = np.array([np.cos(aa), 0.0, np.sin(aa)])
                    tg = np.array([-np.sin(aa), 0.0, np.cos(aa)])
                    q.append((M.v(np.array([x, bot, z]) + rr * d, sign * d, tg), M.v(np.array([x, top, z]) + rr * d, sign * d, tg)))
                (b0, t0), (b1, t1) = q
                M.tri(b0, t0, t1); M.tri(b0, t1, b1)
            c = [ch.v(np.array([x, top, z]) + rr * np.array([np.cos(aa), 0, np.sin(aa)]), up, [1.0, 0, 0]) for aa in (a, a2) for rr in (r, r - WALL)]
            ch.tri(c[0], c[2], c[3]); ch.tri(c[0], c[3], c[1])
    # plate: two overlapping round flanges (a figure 8, like the reference photo), each with a round hole for its pipe, 3 mm above the hood
    from scipy.spatial import Delaunay
    cs = np.array([[x, z] for x, z, _, _ in pipes], float)
    ro = np.array([r + plate for _, _, r, _ in pipes])             # flange outer radii
    rh = np.array([r + 0.002 for _, _, r, _ in pipes])             # holes just outside the pipe walls
    d = np.linalg.norm(cs[1] - cs[0])
    c = cs[0] + (cs[1] - cs[0]) / d * ((d + ro[0] - ro[1]) / 2)     # a point inside both flanges: the figure 8 is star-shaped around it
    hull = hull_of([(x, z, r + plate, 0) for (x, z, r, _) in pipes], 0.0)      # tangent lines join the two circles (the red lines in the tester's screenshot)
    hd = Delaunay(hull)
    def edge(a):
        return ray_hull(hull, c, a)
    pts = [c + edge(a) * np.array([np.cos(a), np.sin(a)]) for a in np.linspace(0, 2 * np.pi, 128, endpoint=False)]
    for ci, r in zip(cs, rh):
        pts += [ci + r * np.array([np.cos(a), np.sin(a)]) for a in np.linspace(0, 2 * np.pi, 40, endpoint=False)]
    gx, gz = np.meshgrid(np.arange(cs[:, 0].min() - 0.1, cs[:, 0].max() + 0.1, 0.006), np.arange(cs[:, 1].min() - 0.1, cs[:, 1].max() + 0.1, 0.006))
    for q in np.c_[gx.ravel(), gz.ravel()]:
        if hd.find_simplex(q) >= 0 and all(np.linalg.norm(q - ci) > r + 0.004 for ci, r in zip(cs, rh)):
            pts.append(q)
    pts = np.array(pts)
    mid = (surf(c[0], c[1]) or 0.0)
    ids = [bk.v([p[0], (surf(p[0], p[1]) or mid) + 0.003, p[1]], up, [1.0, 0, 0]) for p in pts]      # matt dark plate (like the reference photos)
    for a, b, e in Delaunay(pts).simplices:
        cen = (pts[a] + pts[b] + pts[e]) / 3
        if all(np.linalg.norm(cen - ci) > r for ci, r in zip(cs, rh)) and hd.find_simplex(cen) >= 0:
            bk.tri(ids[a], ids[b], ids[e])
    # rivets: small chrome domes along the plate, about every 5 cm, inside its border
    inner = hull_of([(x, z, r + plate - 0.0125, 0) for (x, z, r, _) in pipes], 0.0)
    seg = np.vstack([inner, inner[:1]])
    lens = np.linalg.norm(np.diff(seg, axis=0), axis=1)
    cum = np.r_[0.0, np.cumsum(lens)]
    nr = max(8, int(round(cum[-1] / 0.048)))                       # one rivet about every 26 mm, evenly all the way round
    pos_r = []
    for s_ in np.linspace(0, cum[-1], nr, endpoint=False):
        i = min(int(np.searchsorted(cum, s_, side="right") - 1), len(lens) - 1)
        pos_r.append(seg[i] + (seg[i + 1] - seg[i]) * ((s_ - cum[i]) / max(lens[i], 1e-9)))
    rr_, hh = 0.0042, 0.0032
    for q in pos_r:
        if any(np.linalg.norm(q - ci) < r + 0.006 for ci, r in zip(cs, rh)):
            continue
        y = (surf(q[0], q[1]) or mid) + 0.003
        rings = [(0.0, hh), (rr_ * 0.55, hh * 0.85), (rr_ * 0.95, hh * 0.45), (rr_, 0.0)]
        grid = []
        for rad, dy in rings:
            grid.append([ch.v([q[0] + rad * np.cos(a), y + dy, q[1] + rad * np.sin(a)],
                              [np.cos(a) * rad / rr_, 1.0 - rad / rr_ * 0.6, np.sin(a) * rad / rr_], [1.0, 0, 0])
                         for a in np.linspace(0, 2 * np.pi, 8, endpoint=False)])
        for i in range(len(rings) - 1):
            for k in range(8):
                a, b = grid[i][k], grid[i][(k + 1) % 8]
                c2, d2 = grid[i + 1][k], grid[i + 1][(k + 1) % 8]
                if i == 0:
                    ch.tri(a, c2, d2)
                else:
                    ch.tri(a, c2, d2); ch.tri(a, d2, b)
    # dark cap inside each pipe: follows the hood surface (rings of vertices, each at the hood height + 3 mm), so the hood never clips through
    for x, z, r, _ in pipes:
        radii = np.linspace(0.0, r - WALL, 5)
        grid = [[bk.v([x + rr * np.cos(a), (surf(x + rr * np.cos(a), z + rr * np.sin(a)) or mid) + 0.003, z + rr * np.sin(a)], up, [1.0, 0, 0])
                 for a in np.linspace(0, 2 * np.pi, 24, endpoint=False)] if rr > 0 else [bk.v([x, (surf(x, z) or mid) + 0.003, z], up, [1.0, 0, 0])] * 24
                for rr in radii]
        for i in range(len(radii) - 1):
            for k in range(24):
                a, b = grid[i][k], grid[i][(k + 1) % 24]
                c, d2 = grid[i + 1][k], grid[i + 1][(k + 1) % 24]
                if i > 0:
                    bk.tri(a, c, d2); bk.tri(a, d2, b)
                else:
                    bk.tri(a, c, d2)
    return {"chrome": ch.done(), "black": bk.done()}


def rear_parts(spec):
    """A straight 'Japanese exit' built from the tester's HKS Hi-Power titanium muffler model (HIPOWERTITANIUM.obj, units cm, measured ring by
    ring; no branding, that is texture only): a 99 mm tip pipe (wall 1.8 mm), a thin welded flange ring 189 mm across 63 mm behind the open end,
    a 119 mm neck and a 140 mm can behind it, running forward under the car. Chrome = every metal surface, black = the dark inside of the tip."""
    ch, bk = Mesh(), Mesh()
    x0, y0, zo = spec["x"], spec["y"], spec["z_out"]
    N = 40
    ang = np.linspace(0, 2 * np.pi, N, endpoint=False)
    s = 0.01
    z_ring = zo - 0.063          # flange ring position from the open end (model: 6.3 cm)
    ring_t = 0.004
    tip_o, tip_i, ring_r, neck_r, can_r = 0.0496, 0.0478, 0.0943, 0.0597, 0.070
    can_len = spec.get("can_len", 0.40)
    z_neck = z_ring - 0.023
    z_can_end = z_neck - can_len

    def pt(r, a, z):
        return [x0 + r * np.cos(a), y0 + r * np.sin(a), z]

    gam = np.radians(spec.get("slash", 35.0))     # slash cut: the open end is cut on a slant, longest at the bottom, like a Japanese slash-cut tip
    zend = lambda a: zo - np.tan(gam) * tip_o * np.sin(a)
    n_cut = np.array([0.0, np.sin(gam), np.cos(gam)])         # normal of the slanted end face (towards the rear and up)

    def tube(za, zb, r, sign):                 # wall between za (rear end, float or f(angle)) and z=zb (front end); sign +1 outside facing, -1 inside
        za_ = za if callable(za) else (lambda a: za)
        for k, a in enumerate(ang):
            a2 = ang[(k + 1) % N]
            n0, n1 = sign * np.array([np.cos(a), np.sin(a), 0.0]), sign * np.array([np.cos(a2), np.sin(a2), 0.0])
            tg = np.array([0.0, 0.0, 1.0])
            v = [ch.v(pt(r, a, za_(a)), n0, tg), ch.v(pt(r, a, zb), n0, tg), ch.v(pt(r, a2, za_(a2)), n1, tg), ch.v(pt(r, a2, zb), n1, tg)]
            ch.tri(v[0], v[1], v[3]); ch.tri(v[0], v[3], v[2])

    def annulus(z, r_in, r_out, nz):           # flat ring facing +z (nz=1, towards the rear) or -z
        n = np.array([0.0, 0.0, nz])
        for k, a in enumerate(ang):
            a2 = ang[(k + 1) % N]
            v = [ch.v(pt(r, aa, z), n, [1.0, 0, 0]) for aa in (a, a2) for r in (r_in, r_out)]
            ch.tri(v[0], v[2], v[3]); ch.tri(v[0], v[3], v[1])

    def cut_rim(r_in, r_out):                  # the slanted end face (a thin ring)
        for k, a in enumerate(ang):
            a2 = ang[(k + 1) % N]
            v = [ch.v(pt(r, aa, zend(aa)), n_cut, [1.0, 0, 0]) for aa in (a, a2) for r in (r_in, r_out)]
            ch.tri(v[0], v[2], v[3]); ch.tri(v[0], v[3], v[1])
    # no big flange disc (the tester called it "that crappy extra bit"): the tip comes straight out of the bumper
    tube(zend, z_ring - 0.03, tip_o, +1)       # tip, outside
    tube(zend, z_ring - 0.05, tip_i, -1)       # tip, inside
    cut_rim(tip_i, tip_o)                      # slanted open end
    z_neck = z_ring - 0.03
    annulus(z_neck, tip_o, can_r, -1)          # shoulder into the can
    tube(z_neck, z_can_end, can_r, +1)             # can
    annulus(z_can_end, 0.0005, can_r, -1)          # can end cap
    # dark inside: cap 14 cm deep in the tip
    zc = zo - 0.14
    c0 = bk.v([x0, y0, zc], [0.0, 0.0, 1.0], [1.0, 0, 0])
    ids = [bk.v(pt(tip_i, a, zc), [0.0, 0.0, 1.0], [1.0, 0, 0]) for a in ang]
    for k in range(N):
        bk.tri(c0, ids[k], ids[(k + 1) % N])
    # angled Japanese exit (reference: the tester's angled single-exit Focus ST video): the whole muffler is tilted about the flange so the
    # tip points down and a little outward, while the can swings up and inward, inside the bumper
    d = np.array([np.sin(np.radians(spec.get("yaw", 10.0))), -np.sin(np.radians(spec.get("pitch", 14.0))), 1.0])
    rot = R.align_vectors([d / np.linalg.norm(d)], [[0.0, 0.0, 1.0]])[0]
    piv = np.array([x0, y0, z_ring])
    out = {}
    for name, m in (("chrome", ch), ("black", bk)):
        P, N_, T_, F_ = m.done()
        out[name] = (rot.apply(P - piv) + piv, rot.apply(N_), rot.apply(T_), F_)
    rear_parts.frame = (rot, piv, x0, y0, zo)          # lets the texture mapping undo the tilt
    return out

# ---------------------------------------------------------------- carbin edits
def mugen_mesh(zf, names, spec, donor="hon_civicmugen_04", lod0=False):
    """The Civic Mugen '04's own exhaust tip (FM4 model, chrome + black parts, slanted cut end) moved onto the Focus's right rear exit.
    -> {'chrome': (P, N, T, F), 'black': ...}; lod0=True takes its high-detail LOD0 file, else its LOD1 mesh from the main file."""
    c = fc.parse(zf.read(names[f"media/cars/{donor}/{donor}{'_lod0' if lod0 else ''}.carbin"]))
    s = next(q for q in c.sections if q.name.lower() == "exhausta")
    pool, lod = (s.lod0, 0) if lod0 else (s.lod, 1)
    pos = cv._world(s, pool)
    out = {}
    cap = None
    for mat in ("chrome", "black"):
        sub = next(x for x in s.subs if x.name == mat and x.lod == lod)
        t = vp._triangles(sub)
        t = t[np.all(t < pool.count, axis=1)]
        ids = np.unique(t)
        remap = {int(v): i for i, v in enumerate(ids)}
        F = np.vectorize(remap.get)(t)
        out[mat] = (pos[ids].copy(), F)
        if mat == "black":
            cap = pos[ids].mean(0)
    # to the Focus: the black cap centre goes to the exit point, scaled, then tilted about a pivot 12 cm behind the tip
    sc = spec.get("scale", 1.1)
    dst = np.array([spec["x"], spec["y"], spec["z_out"]])
    d = np.array([np.sin(np.radians(spec.get("yaw", 8.0))), -np.sin(np.radians(spec.get("pitch", 8.0))), 1.0])
    rot = R.align_vectors([d / np.linalg.norm(d)], [[0.0, 0.0, 1.0]])[0]
    piv = dst - np.array([0, 0, 0.12])
    res = {}
    for mat, (P, F) in out.items():
        P = (P - cap) * sc + dst
        P = rot.apply(P - piv) + piv
        N = np.zeros_like(P)
        tri = P[F]
        fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        for k in range(3):
            np.add.at(N, F[:, k], fn)
        ln = np.linalg.norm(N, axis=1, keepdims=True)
        N = N / np.where(ln > 1e-12, ln, 1.0)
        flip = np.sign(np.einsum("ij,ij->i", N, P - P.mean(0)))
        N = N * np.where(flip == 0, 1.0, flip)[:, None]                     # outward, whatever the winding
        T = np.cross(N, [0.0, 1.0, 0.0])
        bad = np.linalg.norm(T, axis=1) < 1e-6
        T[bad] = [1.0, 0, 0]
        T = T / np.linalg.norm(T, axis=1, keepdims=True)
        res[mat] = (P, N, T, np.vstack([F, F[:, ::-1]]))
    tip = rot.apply(dst - piv) + piv
    return res, tip


def load_glb(path):
    """Minimal GLB reader: -> (positions N x 3, normals N x 3, triangles M x 3), all primitives merged, node transforms applied."""
    import json
    d = Path(path).read_bytes()
    off, js, binc = 12, None, b""
    while off < len(d):
        ln, ty = struct.unpack_from("<II", d, off)
        chunk = d[off + 8: off + 8 + ln]
        off += 8 + ln
        if ty == 0x4E4F534A:
            js = json.loads(chunk)
        elif ty == 0x004E4942:
            binc = chunk

    def acc(i):
        a = js["accessors"][i]
        bv = js["bufferViews"][a["bufferView"]]
        n = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        dt = np.dtype({5120: "i1", 5121: "u1", 5122: "i2", 5123: "u2", 5125: "u4", 5126: "f4"}[a["componentType"]])
        stride = bv.get("byteStride") or n * dt.itemsize
        return np.ndarray((a["count"], n), dtype=dt, buffer=binc, offset=bv.get("byteOffset", 0) + a.get("byteOffset", 0),
                          strides=(stride, dt.itemsize)).copy()

    def node_matrix(n):
        if "matrix" in n:
            return np.array(n["matrix"]).reshape(4, 4).T
        M = np.eye(4)
        if "scale" in n:
            M = np.diag(list(n["scale"]) + [1.0]) @ M
        if "rotation" in n:
            Rm = np.eye(4)
            Rm[:3, :3] = R.from_quat(n["rotation"]).as_matrix()
            M = Rm @ M
        if "translation" in n:
            T = np.eye(4)
            T[:3, 3] = n["translation"]
            M = T @ M
        return M
    Ps, Ns, Fs = [], [], []

    def walk(i, parent):
        n = js["nodes"][i]
        M = parent @ node_matrix(n)
        if "mesh" in n:
            for p in js["meshes"][n["mesh"]]["primitives"]:
                P = acc(p["attributes"]["POSITION"]).astype(float)
                F = acc(p["indices"]).reshape(-1, 3).astype(int) if "indices" in p else np.arange(len(P)).reshape(-1, 3)
                N = acc(p["attributes"]["NORMAL"]).astype(float) if "NORMAL" in p["attributes"] else np.zeros_like(P)
                Ps.append((M[:3, :3] @ P.T).T + M[:3, 3])
                Ns.append((M[:3, :3] @ N.T).T)
                Fs.append(F + sum(len(q) for q in Ps[:-1]))
        for c in n.get("children", []):
            walk(c, M)
    for s in js["scenes"][0]["nodes"]:
        walk(s, np.eye(4))
    return np.vstack(Ps), np.vstack(Ns), np.vstack(Fs)


def glb_rear(spec):
    """The tester's angled Japanese exit (Exhaust.zip, HKS 115 Slash: straight can, bent slash-cut tip) on the Focus's right rear exit.
    The can lies along the car pointing rearward, the tip bends outward and down; the open end sits at (x, y, z_out).
    -> ({'chrome': (P, N, T, F), 'black': ...}, tip centre, flame direction)"""
    P, N, F = load_glb(spec["glb"])
    top0 = P[:, 0].max()
    s = spec["tip_r"] / (np.ptp(P[P[:, 0] > top0 - 0.09][:, 2]) / 2)
    P = P * s                                                                 # scale so the tip pipe is as wide as the old tube (99 mm)
    ex = np.array([1.0, 0, 0])
    lo, hi = P[:, 0].min(), P[:, 0].max()
    ends = {}
    for name, sel in (("min", P[:, 0] < lo + 0.12), ("max", P[:, 0] > hi - 0.12)):
        ends[name] = P[sel][:, 1].mean()
    tipside = "max" if ends["max"] > ends["min"] else "min"                    # the bent end is the one that rises
    sgn = 1.0 if tipside == "max" else -1.0
    ex = ex * sgn                                                               # can -> tip
    X = P[:, 0] * sgn
    top = X.max()
    tipv = P[X > top - 0.09]                                                    # the bent, slash-cut tip pipe
    bodyv = P[(X > top - 0.38) & (X < top - 0.30)]                              # the straight pipe just before the bend
    # no can: it hung out under the bumper in the tester's screenshot. Only the pipe from the neck to the tip is kept (the neck end sits far inside the car).
    keep = (X[F].max(axis=1) > top - 0.26 * s) & (X[F].min(axis=1) > top - 0.28 * s)
    F = F[keep]
    seg = P[X > top - 0.12 * s]                                                     # the final straight segment: its real direction (about 45 degrees off the can axis)
    uu, ss, vt_ = np.linalg.svd(seg - seg.mean(0), full_matrices=False)
    t = vt_[0] * (1.0 if vt_[0][0] * sgn > 0 else -1.0)
    rim_c = P[X > top - 0.012].mean(0)                                          # centre of the open (slash-cut) end
    t = t / np.linalg.norm(t)
    rim_r = float(np.ptp(tipv[:, 2]) / 2)                                       # tip pipe radius (the bend lies in the x-y plane)
    beta = np.arccos(np.clip(ex @ t, -1, 1))
    # same position and direction as the old tube the tester liked: the tip points along d (down and out), the pipe behind the bend runs inward and up
    d = np.array([np.sin(np.radians(spec["yaw"])), -np.sin(np.radians(spec["pitch"])), 1.0])
    d /= np.linalg.norm(d)
    lat = np.array([d[0], d[1], 0.0]) - d * (d[0] * d[0] + d[1] * d[1])
    lat /= np.linalg.norm(lat)
    ex_car = np.cos(beta) * d - np.sin(beta) * lat
    rot = R.align_vectors([ex_car, d], [ex, t])[0]
    dst = np.array([spec["x"], spec["y"], spec["z_out"]])
    Pc = rot.apply(P - rim_c) + dst
    Nc = rot.apply(N)
    ln = np.linalg.norm(Nc, axis=1, keepdims=True)
    Nc = Nc / np.where(ln > 1e-9, ln, 1.0)
    Tc = np.cross(Nc, [0.0, 1.0, 0.0])
    bad = np.linalg.norm(Tc, axis=1) < 1e-6
    Tc[bad] = [1.0, 0, 0]
    Tc = Tc / np.linalg.norm(Tc, axis=1, keepdims=True)
    chrome = (Pc, Nc, Tc, np.vstack([F, F[:, ::-1]]))
    # dark inside: a disc 9 cm down the tip
    tc = rot.apply(t)
    cen = dst - tc * 0.09
    a1 = np.cross(tc, [0, 1.0, 0]); a1 /= np.linalg.norm(a1)
    a2 = np.cross(tc, a1)
    ang = np.linspace(0, 2 * np.pi, 32, endpoint=False)
    ring = [cen + (rim_r * 0.9) * (np.cos(a) * a1 + np.sin(a) * a2) for a in ang]
    Pb = np.vstack([cen] + ring)
    Fb = np.array([[0, 1 + k, 1 + (k + 1) % 32] for k in range(32)])
    Nb = np.tile(tc, (len(Pb), 1))
    Tb = np.tile(a1, (len(Pb), 1))
    black = (Pb, Nb, Tb, np.vstack([Fb, Fb[:, ::-1]]))
    print(f"  glb exit: {len(P)} verts, tip radius {rim_r * 1000:.0f} mm, bend {np.degrees(beta):.0f} deg, tip axis in car {np.round(tc, 2)}")
    return {"chrome": chrome, "black": black}, dst, tc


# ---------------------------------------------------------------- titanium texture (painted into the car's own atlas)
def find_free_rect(carbins, atlas, w_px=64, h_px=32):
    """A w x h pixel block (2048-atlas units, 32 px aligned) that no sub-mesh of the car samples and that is flat in the atlas now.
    carbins: [(carbin, pool_attr)]. -> (x, y, w, h)."""
    G = 256
    cov = np.zeros((G, G), bool)
    lat = [(i / 10, j / 10) for i in range(11) for j in range(11 - i)]
    for c, pa in carbins:
        for s in c.sections:
            pool = getattr(s, pa)
            if not pool.count:
                continue
            v = pool.vertices()
            uvraw = np.ascontiguousarray(v[:, 8:12]).view(">u2").reshape(-1, 2).astype(float) / 65535
            for sub in s.subs:
                t = vp._triangles(sub)
                t = t[np.all(t < pool.count, axis=1)]
                if not len(t):
                    continue
                x = sub.uvxf
                U = np.c_[x[0] + uvraw[:, 0] * x[1], x[2] + uvraw[:, 1] * x[3]]
                tri = U[t]                                           # n x 3 x 2
                for a, b in lat:
                    p = tri[:, 0] * (1 - a - b) + tri[:, 1] * a + tri[:, 2] * b
                    ix = np.clip((p[:, 0] * G).astype(int), 0, G - 1)
                    iy = np.clip((p[:, 1] * G).astype(int), 0, G - 1)
                    cov[iy, ix] = True
    cell = 2048 // G
    k = 3                                                           # one extra free cell all round
    free = ~cov
    H, W = atlas.shape[:2]
    best = None
    for y in range(0, 2048 - h_px, 32):
        for x in range(0, 2048 - w_px, 32):
            cy0, cy1, cx0, cx1 = y // cell - 1, (y + h_px) // cell + 1, x // cell - 1, (x + w_px) // cell + 1
            if cy0 < 0 or cx0 < 0 or cy1 > G or cx1 > G or not free[cy0:cy1, cx0:cx1].all():
                continue
            ys, xs = y * H // 2048, x * W // 2048
            blk = atlas[ys:ys + h_px * H // 2048, xs:xs + w_px * W // 2048, :3].reshape(-1, 3).astype(float)
            score = blk.std(0).sum()
            if best is None or score < best[0]:
                best = (score, (x, y, w_px, h_px))
    if best is None:
        raise SystemExit("no free block in the texture atlas")
    return best[1]


def titanium_patch(base_rgb, alpha):
    """-> f(w, h) = RGBA uint8 patch: u runs around the pipe, v from the open end (row 0) along the pipe: polished lip, burnt band
    gold -> purple -> blue, then brushed steel (axial streaks vary with u only)."""
    base = np.array(base_rgb, float)
    stops = [(0.00, (232, 232, 236)), (0.07, (214, 214, 222)), (0.16, (212, 170, 80)), (0.26, (150, 92, 150)), (0.36, (70, 96, 190)),
             (0.50, (95, 118, 160)), (0.66, (base[0], base[1], base[2])), (1.00, (base[0] * 0.9, base[1] * 0.9, base[2] * 0.9))]
    pv = np.array([s[0] for s in stops])
    pc = np.array([s[1] for s in stops], float)

    def make(w, h):
        v = (np.arange(h) + 0.5) / h
        col = np.stack([np.interp(v, pv, pc[:, i]) for i in range(3)], 1)           # h x 3
        rng = np.random.RandomState(7)
        streak = 1.0 + 0.07 * (rng.rand(w) - 0.5) * 2                                # per-column brushing
        img = col[:, None, :] * streak[None, :, None]
        out = np.zeros((h, w, 4), np.uint8)
        out[..., :3] = np.clip(img, 0, 255).astype(np.uint8)
        out[..., 3] = alpha
        return out
    return make


def paint_patch(data, make, rect):
    """Write make(w, h) into the atlas (DXT5, every mip level that is still 4 px aligned) at rect (x, y, w, h in 2048-atlas pixels)."""
    from fh1_port_textures import xds_info
    info = xds_info(data)
    k = info["w"] / 2048.0
    buf = bytearray(data)
    for lvl, (off, lw, lh, aw, ah) in enumerate(vp._level_layout(info["w"], info["h"], len(data))):
        sc = k / (2 ** lvl)
        x, y, w, h = [int(round(q * sc)) for q in rect]
        if min(w, h) < 4 or x % 4 or y % 4 or w % 4 or h % 4:
            continue
        img = make(w, h)
        bw, bh = lw // 4, lh // 4
        n = aw * ah * 16
        raw = np.frombuffer(bytes(buf[off:off + n]), np.uint8).reshape(-1, 2)[:, ::-1].reshape(-1, 16).copy()
        yy, xx = np.mgrid[0:bh, 0:bw].astype(np.int64)
        addr = vp.f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 16).reshape(bh, bw)
        for by in range(y // 4, (y + h) // 4):
            for bx in range(x // 4, (x + w) // 4):
                blk = img[by * 4 - y:by * 4 - y + 4, bx * 4 - x:bx * 4 - x + 4]
                raw[addr[by, bx]] = np.frombuffer(vp._encode_block(blk), np.uint8)
        buf[off:off + n] = raw.reshape(-1, 2)[:, ::-1].reshape(-1).tobytes()
    return bytes(buf)


def new_key(c, rng):
    used = {p.bone[1] for s in c.sections for p in (s.lod, s.lod0) if len(p.bone) > 1}
    while True:
        k = rng.randrange(1, 0xFFFFFFFF)
        if k not in used:
            return k


def sub_template(c, secname, pool_attr, lod, subname, atlas=None, want=None):
    """(raw 28-byte vertex, uvxf) taken from a sub-mesh of the car itself, so new parts sample the same texture region.
    With atlas (H x W x 4 paint atlas) and want ('bright' | 'median'): the vertex whose texel is the brightest neutral one, or the middle one."""
    s = next(q for q in c.sections if q.name.lower() == secname)
    pool = getattr(s, pool_attr)
    sub = next(x for x in s.subs if x.name == subname and x.lod == lod)
    t = vp._triangles(sub)
    t = t[np.all(t < pool.count, axis=1)]
    ids = np.unique(t)
    v = pool.vertices()[ids]
    if atlas is not None and want == "bright":
        h, w = atlas.shape[:2]
        uv = np.ascontiguousarray(v[:, 8:12]).view(">u2").reshape(-1, 2).astype(float) / 65535
        x = sub.uvxf
        px = np.clip(((x[0] + uv[:, 0] * x[1]) * w).astype(int), 0, w - 1)
        py = np.clip(((x[2] + uv[:, 1] * x[3]) * h).astype(int), 0, h - 1)
        rgb = atlas[py, px, :3].astype(float)
        score = rgb.mean(1) - 2.0 * (rgb.max(1) - rgb.min(1))          # bright and neutral
        return v[int(np.argmax(score))].copy(), list(sub.uvxf)
    return v[len(v) // 2].copy(), list(sub.uvxf)


def load_atlas(zf, names, car):
    from fh1_port_textures import xds_info
    d = bytearray(zf.read(names[f"media/cars/{car}/nodamage_lod0.xds"]))
    i = xds_info(bytes(d))
    off, lw, lh, aw, ah = vp._level_layout(i["w"], i["h"], len(d))[0]
    return vp.xv_level(d, off, lw, lh, aw, ah)


def append_geometry(sec, pool, mesh, tmpl, light=None, ao_floor=None, uv_spread=600.0, uv_fn=None):
    """Append vertices of every material in mesh to the pool; -> {material: first index}.
    light(P) -> N x 4 bytes: baked lighting (vertex bytes 24-27) for the new vertices, e.g. taken from the hood around them;
    ao_floor: raise the template's ambient-occlusion byte to at least this (parts that stand outside the bumper)."""
    old = pool.vertices().copy()
    allpos = [cv._world(sec, pool)]
    raws = [old]
    firsts = {}
    n = len(old)
    for mat, (P, N, T, F) in mesh.items():
        raw = np.tile(tmpl[mat][0], (len(P), 1))
        if light is not None:
            raw[:, 24:28] = light(P)
        elif ao_floor is not None:
            raw[:, 24] = np.maximum(raw[:, 24], ao_floor)
        custom = uv_fn(mat, P) if uv_fn is not None else None
        if custom is not None:       # painted-patch mapping: raw u16 pairs for this material
            raw[:, 8:12] = np.clip(np.round(custom), 0, 65535).astype(">u2").view(np.uint8).reshape(-1, 4)
        elif (uv_spread.get(mat, 600.0) if isinstance(uv_spread, dict) else uv_spread):       # one identical UV on every vertex gave garbage sampling in game (brown "wood grain"): spread them over a few raw units
            sp = uv_spread.get(mat, 600.0) if isinstance(uv_spread, dict) else uv_spread
            uv = np.ascontiguousarray(raw[:, 8:12]).view(">u2").reshape(-1, 2).astype(np.float64)
            uv[:, 0] += (P[:, 0] - P[:, 0].mean()) * sp
            uv[:, 1] += (P[:, 1] + P[:, 2] - (P[:, 1] + P[:, 2]).mean()) * sp
            raw[:, 8:12] = np.clip(np.round(uv), 0, 65535).astype(">u2").view(np.uint8).reshape(-1, 4)
        for i in range(len(P)):
            raw[i, 16:24] = frame_quat(N[i], T[i])
        firsts[mat] = n
        n += len(P)
        allpos.append(P)
        raws.append(raw)
    allpos = np.vstack(allpos)
    o = np.asarray(sec.offset, np.float64)
    bmax = np.maximum(np.abs(allpos - o).max(0), 1e-3) * 1.0005
    allv = np.vstack(raws)
    allv[:, :8] = cv._encode_pos(allpos, sec.offset, bmax)
    pool.data = allv.tobytes()
    pool.count = len(allv)
    sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw
    return firsts


def set_tris(sub, tri):
    sub.indices = np.asarray(tri, dtype=">u4" if sub.index_size == 4 else ">u2").reshape(-1)
    sub.index_type = 4


def add_hoodb(c, pool_attr, lods, opaque_index, spec, rng, tmpl, label, uv_fn=None, chrome_uvxf=None, bake=False):
    """bake=True: the pipes go straight into the car's only hood (section hooda), for a car of its own (clone) - no upgrade needed."""
    if not bake and any(s.name.lower() == "hoodb" for s in c.sections):
        return f"{label}: hoodb already there"
    hooda = next(s for s in c.sections if s.name.lower() == "hooda")
    if bake:
        hb = hooda
    else:
        hb = copy.deepcopy(hooda)
        hb.name = "hoodb"
        for p in (hb.lod, hb.lod0):
            if p.count:
                p.bone = [1, new_key(c, rng)]
    pool = getattr(hb, pool_attr)
    surf = hood_surface(hb, pool, lods)
    mesh = hood_parts(spec["pipes"], spec["plate"], surf)
    # baked lighting for the new parts: the nearest hood paint vertex (they sit in the hood, not under the car)
    from scipy.spatial import cKDTree
    hpos = cv._world(hb, pool)
    body_ids = np.unique(np.concatenate([vp._triangles(x).ravel() for x in hb.subs if x.name == "body" and x.lod in lods]))
    body_ids = body_ids[body_ids < len(hpos)]
    tree = cKDTree(hpos[body_ids][:, [0, 2]])
    hl = pool.vertices()[body_ids][:, 24:28].copy()
    firsts = append_geometry(hb, pool, mesh, tmpl, light=lambda P: hl[tree.query(P[:, [0, 2]])[1]], uv_fn=uv_fn)
    proto = next(x for x in hb.subs if x.name == "black" and x.lod in lods)
    for lod in lods:
        for mat, (_, _, _, F) in mesh.items():
            tri = np.asarray(F) + firsts[mat]
            ex = next((x for x in hb.subs if x.lod == lod and x.name == mat), None)
            if ex is not None:
                set_tris(ex, np.vstack([vp._triangles(ex), tri]))
                if mat == "chrome":
                    ex.uvxf = chrome_uvxf or tmpl[mat][1]
            else:
                ns = copy.deepcopy(proto)
                ns.name, ns.lod, ns.uvxf = mat, lod, ((chrome_uvxf or tmpl[mat][1]) if mat == "chrome" else tmpl[mat][1])
                ns.index_size = 4
                set_tris(ns, tri)
                hb.subs.append(ns)
    if not bake:
        c.sections.append(hb)
    si_a, si_b = c.sections.index(hooda), (c.sections.index(hooda) if bake else len(c.sections) - 1)
    _, arr, _ = cv.draw_lists(c.header)
    if not bake:
        for a in arr:
            for e in list(a):
                if (e >> 16) == si_a:
                    a.append((si_b << 16) | (e & 0xFFFF))
    for j, x in enumerate(hb.subs):
        if x.name == "chrome" and x.lod in lods:
            arr[opaque_index(x.lod)].append((si_b << 16) | j)
    c.header = cv.set_draw_lists(c.header, arr)
    return f"{label}: hoodb added ({sum(len(m[0]) for m in mesh.values())} new vertices, LODs {list(lods)})"


def replace_rear(c, pool_attr, lods, mesh, label, atlas, uv_fn=None, chrome_uvxf=None):
    """exhaustLa/Ra -> one big exit. FH1 draws the exhaust parts by section name and ignores the draw lists for them (removing the
    entries left the old left tip visible in game), so the old geometry is made degenerate instead: every sub-mesh of exhaustLa and the
    non-chrome/black ones of exhaustRa get one zero-area triangle; exhaustRa's chrome/black get the new pipe."""
    names = {s.name.lower(): s for s in c.sections}
    if "exhaustla" not in names or "exhaustra" not in names:
        return f"{label}: no exhaust sections"
    ra, la = names["exhaustra"], names["exhaustla"]
    pool = getattr(ra, pool_attr)
    tmpl = {m: sub_template(c, "exhaustra", pool_attr, lods[0], m) for m in mesh}       # exhaustRa's chrome texel is a flat metal grey
    # baked lighting from the rear bumper's paint around the exit (it sits outside the bumper, not under the car)
    from scipy.spatial import cKDTree
    bump = next(s for s in c.sections if s.name.lower() == "bumperrb")
    bp = getattr(bump, pool_attr)
    bpos = cv._world(bump, bp)
    bids = np.unique(np.concatenate([vp._triangles(x).ravel() for x in bump.subs if x.name == "body" and x.lod in lods]))
    bids = bids[bids < len(bpos)]
    sel = bids[(bpos[bids][:, 1] > 0.15) & (bpos[bids][:, 2] > 2.0)]
    tree = cKDTree(bpos[sel])
    bl = bp.vertices()[sel][:, 24:28].copy()
    firsts = append_geometry(ra, pool, mesh, tmpl, light=lambda P: bl[tree.query(P)[1]], uv_fn=uv_fn)
    for lod in lods:
        for mat, (_, _, _, F) in mesh.items():
            for x in ra.subs:
                if x.name == mat and x.lod == lod:
                    set_tris(x, np.asarray(F) + firsts[mat])
                    x.uvxf = (chrome_uvxf or tmpl[mat][1]) if mat == "chrome" else tmpl[mat][1]
    for s in (la, ra):
        for x in s.subs:
            if s is la or x.name not in mesh:
                set_tris(x, np.array([[0, 0, 0]]))
    return f"{label}: rear exit replaced ({len(mesh['chrome'][0]) + len(mesh['black'][0])} new vertices), old tips degenerate"


def set_emitters(c, pipes_abs):
    """Move every backfire emitter to a flame point and aim it. Block@2 is a 4x4 row matrix (translation in row 4) whose THIRD row is the
    flame axis (tested in game: identity = straight back). The version the tester confirmed ("the flames are fixed", 22 Nov 2026): CarAttribs
    override OFF, emitter 0 = hood pipe with third row = up, emitter 1 = invisible rear flame with identity (back), the same frame in both
    blocks, words 30-32 left stock. Later "improvements" (official-car two-block layout, tilted first row) BROKE it - do not change."""
    h = bytearray(c.header)
    nl = struct.unpack_from(">I", h, 0x154)[0]
    base = 32 * nl + 4
    cnt = struct.unpack_from(">I", h, base + 0x160)[0]
    up_rows = (np.array([1.0, 0, 0]), np.array([0, 0, -1.0]), np.array([0, 1.0, 0]))        # third row = up
    back_rows = (np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0]))      # identity = straight back
    for i in range(cnt):
        x, z, y = pipes_abs[min(i, len(pipes_abs) - 1)]
        rows = back_rows if (REAR_FLAME and i == 1 and len(pipes_abs) > 1) else up_rows
        o = base + 0x168 + i * EXHAUST_ENTRY
        struct.pack_into(">3f", h, o + 14 * 4, x, y, z)
        for b0 in (2, 18):
            for k, row in enumerate(rows):
                struct.pack_into(">4f", h, o + (b0 + 4 * k) * 4, row[0], row[1], row[2], 0.0)
    c.header = bytes(h)
    return cnt


BACKFIRE_TIMES = (60.0, 140.0)       # per-car <BackfireSettings BackfireMinRandTime/MaxRandTime> (CarAttribs version >= 8; found in the exe, no official car uses it; units guessed: ms)


def upgrade_attribs(text: str, donor: str | None, pitch: float, backfire: tuple | None = None) -> str:
    """FM4 v15 -> v17 with the donor's <General> (flame direction override: straight up) and <DamageScrape>."""
    general = (f'<General Version="3" OpenCockpit="0" SLODDropShadowScale="2.000000" OverrideBackireDirection="{1 if OVERRIDE_ON else 0}" '
               f'BackirePitch="{pitch:.6f}" BackfireYaw="0.000000"/>')
    text = re.sub(r'(<CarAttributes\s+Version=")\d+(")', r"\g<1>17\2", text, count=1)
    m = re.search(r"<General\b[^>]*/>", text)
    if backfire:
        general += f'\n  <BackfireSettings BackfireMinRandTime="{backfire[0]:.6f}" BackfireMaxRandTime="{backfire[1]:.6f}" />'
    text = text[:m.start()] + general + text[m.end():] if m else text.replace("<CarAttributes", "<CarAttributes", 1)
    if donor:
        d = re.search(r"<DamageScrape\b[^>]*/>", donor)
        if d:
            text = re.sub(r"<DamageScrape\b[^>]*/>", lambda _: d.group(0), text, count=1)
    return text


# ---------------------------------------------------------------- database
def add_hood_row(db: Path, car: str, price: int, mass: float, manufacturer: int) -> str:
    con = sqlite3.connect(db)
    row = con.execute("select Id from Data_Car where MediaName=? collate nocase", (car,)).fetchone()
    if not row:
        con.close()
        return "car not in this database"
    body = row[0] * 1000
    if con.execute("select 1 from List_UpgradeCarBodyHood where CarBodyID=? and Sequence=1", (body,)).fetchone():
        con.execute("update List_UpgradeCarBodyHood set ManufacturerId=?, Price=?, MassDiff=? where CarBodyID=? and Sequence=1", (manufacturer, price, mass, body))
        con.commit(); con.close()
        return "hood row already there: manufacturer / price updated"
    cols = [x[1] for x in con.execute("pragma table_info(List_UpgradeCarBodyHood)")]
    vals = {"Id": body + 1, "CarBodyID": body, "Level": 1, "IsStock": 0, "Sequence": 1, "ManufacturerId": manufacturer, "PartsStringId": "109",
            "MassDiff": mass, "WeightDistDiff": 0.0, "DragScale": 1.0, "WindInstabilityScale": 1.0, "Price": price}
    con.execute(f"insert into List_UpgradeCarBodyHood ({','.join(cols)}) values ({','.join('?' * len(cols))})", [vals.get(k, 0) for k in cols])
    con.commit()
    ok = con.execute("pragma integrity_check").fetchone()[0]
    con.close()
    return f"hood row {body + 1} added (Level 1, Sequence 1, price {price}, manufacturer {manufacturer}); integrity {ok}"


# ---------------------------------------------------------------- driver
BAKED: dict = {}          # bake mode result: {path relative to the car folder: bytes}


def main(package: Path, dest: Path, car: str, bake: bool = False):
    car = car.lower()
    spec = CARS[car]
    dest.mkdir(parents=True, exist_ok=True)
    rng = random.Random(car + "hoodb")
    key = lambda s: f"media/cars/{car}/{car}{s}.carbin"
    donor = None
    for path in (package / "Media/DLCZips").glob("*.zip"):
        with zipfile.ZipFile(path) as zf:
            nm = {n.lower(): n for n in zf.namelist()}
            if "media/cars/che_corvettez06_02/carattribs.xml" in nm:
                donor = zf.read(nm["media/cars/che_corvettez06_02/carattribs.xml"]).decode("utf-8", "replace")
    done = False
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if key("") not in names:
                continue
            m, l0, ck = (fc.parse(zf.read(names[key(s)])) for s in ("", "_lod0", "_cockpit"))
            atlas = load_atlas(zf, names, car)
            tm = {mat: sub_template(m, "exhaustra", "lod", 1, mat) for mat in ("chrome", "black")}       # flat metal grey / dark grey texels
            tk = {mat: sub_template(l0, "exhaustra", "lod0", 0, mat) for mat in ("chrome", "black")}
            # texture: the car's own brushed-metal pipe block in the atlas (x 565-690, y 1994-2036 of 2048: opaque grey with a highlight line), not painted, just mapped
            cuv = [565 / 2048, 125 / 2048, 1994 / 2048, 42 / 2048, 0.0, 0.0, 0.0, 0.0]
            hood_uv = lambda mat, P: (np.c_[((P[:, 0] * 41 + P[:, 2] * 23) % 1.0) * 65535, np.full(len(P), 0.55 * 65535)] if mat == "chrome" else None)
            print(add_hoodb(m, "lod", (1, 2, 3, 4), lambda lod: 4 + lod, spec, rng, tm, "driving", uv_fn=hood_uv, chrome_uvxf=cuv, bake=bake))
            print(add_hoodb(ck, "lod0", (0,), lambda lod: 1, spec, rng, tk, "cockpit", uv_fn=hood_uv, chrome_uvxf=cuv, bake=bake))
            mm = rear_parts(spec["rear"])
            rot_, piv_, fx, fy, fzo = rear_parts.frame
            inv_ = rot_.inv()

            def rear_uv(mat, P):
                if mat != "chrome":
                    return None
                loc = inv_.apply(P - piv_) + piv_
                a = np.arctan2(loc[:, 1] - fy, loc[:, 0] - fx) / (2 * np.pi) + 0.5
                sv = np.clip((fzo - loc[:, 2]) / 0.14, 0.0, 1.0)
                return np.c_[sv * 65535, np.abs(2 * a - 1) * 65535]          # u along the pipe, v around it
            rr = spec["rear"]
            dd = np.array([np.sin(np.radians(rr["yaw"])), -np.sin(np.radians(rr["pitch"])), 1.0])
            tip = np.array([rr["x"], rr["y"], rr["z_out"] - 0.063]) + R.align_vectors([dd / np.linalg.norm(dd)], [[0.0, 0.0, 1.0]])[0].apply([0, 0, 0.063])
            print(replace_rear(m, "lod", (1, 2, 3, 4), mm, "driving", atlas, uv_fn=rear_uv, chrome_uvxf=cuv))
            print(replace_rear(l0, "lod0", (0,), mm, "_lod0", atlas, uv_fn=rear_uv, chrome_uvxf=cuv))
            hooda = next(s for s in m.sections if s.name.lower() == "hooda")
            surf = hood_surface(hooda, hooda.lod, (1,))
            tops = [(x, z, (surf(x, z) or 0.0) + 0.03) for x, z, r, h in (spec["pipes"][:1] if REAR_FLAME else spec["pipes"])]       # flame 1 (and 2): out of the hood pipe(s)
            if REAR_FLAME:
                tops.append((tip[0], tip[2] + 0.03, tip[1]))
            # (emitter order: 0 = hood pipe, 1 = rear exit)
            if os.environ.get("FLAME_DIAG"):        # diagnostic: both flames at the rear exit (0 = tilted 45 up, 1 = straight back), override off
                tops = [(tip[0] - 0.12, tip[2] + 0.03, tip[1]), (tip[0], tip[2] + 0.03, tip[1])]
            n = set_emitters(m, tops)
            print(f"backfire emitters: {n} moved to {[tuple(round(v, 3) for v in t) for t in tops]}")
            if bake:            # the WRC wing as its own new wing part (wingc/wingd: which letter the shop row uses is not known, both exist; unused ones stay hidden)
                import wrc_wing
                print(wrc_wing.add_wing_sections(l0, "lod0", ("wingc",), rng, "_lod0"))
                print(wrc_wing.add_wing_sections(m, "lod", ("wingc",), rng, "driving"))
                print("   wing lighting bytes (AO, SH1-3):", wrc_wing.LAST_CONST.tolist())
            updates = {}
            for suffix, obj in (("", m), ("_lod0", l0), ("_cockpit", ck)):
                data = fc.build(obj)
                back = fc.parse(data)
                updates[names[key(suffix)]] = data
                st = f"media/cars/{car}/stripped_{car}{suffix}.carbin"
                if st in names:
                    updates[names[st]] = fc.build(back, stripped=True)
            ka = f"media/cars/{car}/carattribs.xml"
            ca = zf.read(names[ka]).decode("utf-8", "replace")
            if 'Version="17"' not in ca:
                updates[names[ka]] = upgrade_attribs(ca, donor, spec["flame_pitch"], BACKFIRE_TIMES if bake else None).encode("utf-8")
                print(f"CarAttribs: upgraded to v17, flames pitch {spec['flame_pitch']} (straight up, direction overridden)")
            if bake:
                for k, v in updates.items():
                    BAKED[re.sub(r"(?i)^media/cars/[^/]+/", "", k)] = v
                for rel, data in BAKED.items():
                    (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                    (dest / rel).write_bytes(data)
                print("baked files:", sorted(BAKED))
            else:
                vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name)
            done = True
    if not done:
        raise SystemExit(f"{car} not found in {package}")
    for db in ([] if bake else (package / "Media/DLCZips").glob("*_pri_99/Media/db/patch/*_merge.slt")):
        out = dest / db.name
        shutil.copy2(db, out)
        print("database:", add_hood_row(out, car, spec["price"], spec["mass"], spec["manufacturer"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--car", default="for_focusst_06")
    ap.add_argument("--bake", action="store_true", help="pipes into the only hood, no upgrade row (for a clone)")
    a = ap.parse_args()
    main(a.package, a.destination, a.car, a.bake)

