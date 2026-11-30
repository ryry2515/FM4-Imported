"""
fm4_to_fh1.py - convert Forza Motorsport 4 car models to Forza Horizon 1 (same engine generation).

Everything here was derived by diffing the *same car* (MAZ_Miata_94) in both games:

  versions : section 3, lod0-pool word 2 -> 3, sub-mesh index-buffer version 3 -> 4.
  sections : identical layout except FH1 adds a storage block after every vertex/stream buffer
             header (u32 flag: 1 = payload present, [u32 resource key]; 0 = empty) and a u32 flag
             after each sub-mesh's index-buffer version word. Section version becomes 3.
  vertices : 32 -> 28 bytes. Bytes 0-23 (position, UV0, UV1, frame quaternion) are copied
             verbatim (identical in 97.5% of 112k matched vertices). FM4's 4 x i16 lighting terms
             become FH1's 4 bytes = value/258 (byte 0 unsigned AO, bytes 1-3 signed SH);
             fitted on the matched vertices: byte0 96% exact, bytes1-3 95-99% within +-1.
  headers  : brakes / wheels: only the version word changes 0x10 -> 0x11.
             body (main/lod0/cockpit): FH1 = [5] + FM4[0x4:0x154] + u32 light_count + lights
             + u32 0x11 + FM4[0x158:]. FM4[0x158:] (B, C and the per-LOD (section<<16|sub) draw
             lists) is copied unchanged, so every section keeps FM4 order and numbering.
             The 32-byte light records (position, facing, side, type, RGB, intensity) only
             exist in FH1; they reference no sections.
"""

from __future__ import annotations

import copy
import random
import re
import struct

import numpy as np

import fh1_carbin as fc
import fm4_carbin as f4

FH1_SECTION_VERSION = 3


def transcode_vertices(data: bytes, count: int) -> bytes:
    """FM4 32-byte vertices -> FH1 28-byte vertices."""
    if not count:
        return b""
    v = np.frombuffer(data, np.uint8).reshape(count, 32)
    out = np.empty((count, 28), np.uint8)
    out[:, :24] = v[:, :24]
    t = np.ascontiguousarray(v[:, 24:32]).view(">i2").reshape(-1, 4).astype(np.float64)
    out[:, 24] = np.clip(np.floor(t[:, 0] / 258.0 + 0.5), 0, 255).astype(np.uint8)
    coef = ((-0.94932, 0.00383), (0.929133, 0.003886), (0.01598, 0.003876))
    for k, (c0, c1) in enumerate(coef, start=1):
        out[:, 24 + k] = np.clip(np.round(c0 + c1 * t[:, k]), -128, 127).astype(np.int8).view(np.uint8)
    return out.tobytes()


class KeyGen:
    """Unique 32-bit resource keys for FH1 buffers (FH1 stores one per buffer; semantics unknown,
    so they are kept unique and non-zero)."""

    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.used = set()

    def __call__(self):
        while True:
            k = self.rng.randrange(1, 0xFFFFFFFF)
            if k not in self.used:
                self.used.add(k)
                return k


def _pool(p: fc.Pool, keys: KeyGen) -> fc.Pool:
    if not p.count:
        return fc.Pool(0, p.stride, [0], b"")
    if p.stride != 32:
        raise ValueError(f"unexpected FM4 vertex stride {p.stride}")
    return fc.Pool(p.count, 28, [1, keys()], transcode_vertices(p.data, p.count))


def convert_section(s: fc.Section, keys: KeyGen) -> fc.Section:
    o = copy.deepcopy(s)
    o.version = FH1_SECTION_VERSION
    o.lod = _pool(s.lod, keys)
    o.lod0 = _pool(s.lod0, keys)
    o.raw4c = struct.pack(">I", 3)                     # lod0 pool version 2 -> 3
    for sb in o.subs:
        sb.rawver = struct.pack(">II", 4, 0)            # index buffer version 3 -> 4, + FH1 storage flag
    # FM4's per-vertex damage streams use a different encoding from FH1's (no mapping exists:
    # FH1 stores a few zone/weight values, FM4 fills all 4 bytes); copied verbatim they explode the
    # damage model. FH1 itself ships parts without these streams (glass, interior, some upgrades),
    # so leave them empty: parts stay rigid but still scratch/detach.
    o.streams = [fc.Stream(FH1_SECTION_VERSION, 0, 0, [0], b"") for _ in s.streams]
    o.tail5 = s.tail5[:4] + b"\x00"
    o.trailer = b""
    return o


def _clean_block_a(h4: bytes) -> bytes:
    """FM4 leaves stray memory (pointers, NaNs, 1e33 floats) in 0x004-0x154; FH1 reads those words
    (garbage here exploded the damage model), so the block is rebuilt from zeros, keeping only the
    cockpit transform. The four per-wheel-corner records at 0x04/0x44/0x84/0xC4 stay zero too: FM4's
    values there mean something else to FH1 and shrink the wheels at LOD1+; UDLC's FM4 ports zero them
    (checked on BMW_M5E28_88) and their wheels are right."""
    a = bytearray(0x150)                               # file offsets 0x004 .. 0x154
    if all(abs(struct.unpack_from(">f", h4, o)[0] - 1.0) < 1e-3 for o in (0x114, 0x128, 0x13C)):
        blk = h4[0x104:0x154]                          # cockpit 3x4 transform + extras
        if all(np.isfinite(struct.unpack(">20f", blk))):
            a[0x100:0x150] = blk
    return bytes(a)


EXHAUST_ENTRY = 0x8C


def set_exhausts(fm4_header: bytes, outlets: list[tuple[float, float, float]]) -> bytes:
    """Rewrite the exhaust/backfire emitter list (FM4 'B' block at 0x160: count, ?, count x 0x8C).
    Entry: parent -1, 4x4 local matrix (position at words 14-16), second matrix, side flag
    (2 = left/-x, 3 = right/+x) - layout confirmed on the FH1 Miata (1 outlet) and 370Z (2)."""
    n = struct.unpack_from(">I", fm4_header, 0x160)[0]
    if not n or not outlets:
        return fm4_header
    # Count and side flags must stay as they are: each flag binds the emitter to an exhaust part
    # (2 -> exhaustL*, 3 -> exhaustR*); adding an emitter for a side the car has no part for
    # crashed FH1 at load. Only positions move, to the nearest outlet on the same side.
    # Orientation: the flame shoots along the emitter's local Z axis (third row). With the direction in
    # the first row the FE's flames came out sideways in game - exactly along the third row we had
    # written; FH1's own Miata/Countach/GT use the identity (Z = straight back, +z is the rear in FH1).
    out = bytearray(fm4_header)
    for i in range(n):
        o = 0x168 + i * EXHAUST_ENTRY
        flag = struct.unpack_from(">I", out, o + 34 * 4)[0]
        same_side = [p for p in outlets if (p[0][0] < 0) == (flag == 2)] or list(outlets)
        old = struct.unpack_from(">3f", out, o + 14 * 4)
        pos, d = min(same_side, key=lambda p: (p[0][0] - old[0]) ** 2 + (p[0][1] - old[1]) ** 2)
        struct.pack_into(">3f", out, o + 14 * 4, *pos)
        if d is not None:
            z = np.asarray(d, float); z /= np.linalg.norm(z)
            up = np.array([0.0, 1.0, 0.0]) if abs(z[1]) < 0.9 else np.array([0.0, 0.0, -1.0])
            y = up - up.dot(z) * z; y /= np.linalg.norm(y)
            x = np.cross(y, z)                           # right-handed, identity when z = +z
            for base in (2, 18):                         # local matrix and the second (same rotation)
                for r, row in enumerate((x, y, z)):
                    struct.pack_into(">4f", out, o + (base + 4 * r) * 4, row[0], row[1], row[2], 0.0)
    return bytes(out)


def body_header(fm4_header: bytes, lights: bytes, nlights: int) -> bytes:
    if struct.unpack_from(">I", fm4_header, 0)[0] != 2:
        raise ValueError("expected an FM4 type-2 body header")
    return (struct.pack(">I", 5) + _clean_block_a(fm4_header) + struct.pack(">I", nlights) + lights
            + struct.pack(">I", 0x11) + fm4_header[0x158:])


def simple_header(fm4_header: bytes) -> bytes:
    """Brakes (type 1) and wheels (type 3): version word 0x10 -> 0x11."""
    t = struct.unpack_from(">I", fm4_header, 0)[0]
    off = 4 if t == 1 else 0x48
    if struct.unpack_from(">I", fm4_header, off)[0] != 0x10:
        raise ValueError(f"version word not found at {off:#x} (type {t})")
    return fm4_header[:off] + struct.pack(">I", 0x11) + fm4_header[off + 4:]


def convert_carbin(data: bytes, *, lights: bytes = b"", nlights: int = 0, seed: int = 1,
                   exhausts: list | None = None) -> fc.Carbin:
    c = f4.parse(data)
    keys = KeyGen(seed)
    h = set_exhausts(c.header, exhausts) if (exhausts and c.type_id == 2) else c.header
    hdr = body_header(h, lights, nlights) if c.type_id == 2 else simple_header(c.header)
    return fc.Carbin(hdr, [convert_section(s, keys) for s in c.sections], c.footer, 5 if c.type_id == 2 else c.type_id)


# ---------------------------------------------------------------------------
# section merging (e.g. an engine that pokes through the hood into the cockpit view)
# ---------------------------------------------------------------------------

def _world(sec: fc.Section, pool: fc.Pool) -> np.ndarray:
    v = pool.vertices()
    raw = np.ascontiguousarray(v[:, :8]).view(">i2").reshape(-1, 4).astype(np.float64) / 32767
    return raw[:, :3] * raw[:, 3:4] * np.linalg.norm(sec.bmax) + np.asarray(sec.offset, np.float64)


def _encode_pos(pos: np.ndarray, offset, bmax) -> np.ndarray:
    v = (pos - np.asarray(offset, np.float64)) / max(np.linalg.norm(bmax), 1e-9)
    w = np.linalg.norm(v, axis=1)
    xyz = np.where(w[:, None] > 1e-9, v / np.maximum(w[:, None], 1e-12), [[1.0, 0, 0]])
    p4 = np.column_stack([xyz, np.minimum(w, 1.0)])
    return np.round(np.clip(p4, -1, 1) * 32767).astype(">i2").view(np.uint8).reshape(-1, 8)


def fit_wheel_lod0(c: fc.Carbin, tol: float = 0.08) -> float:
    """FM4 ships some close-up (LOD0) rims at a generic ~14" size and scales them at run time; FH1 draws them
    as stored, so the wheel shrinks up close / in photo mode. Scale LOD0 radially (around the axle, X kept)
    to the LOD1 rim radius. Returns the scale applied (1.0 = left alone)."""
    s = c.sections[0]
    if not s.lod.count or not s.lod0.count:
        return 1.0
    def rim_r(pool, lod):
        P = _world(s, pool); r = np.hypot(P[:, 1] - s.offset[1], P[:, 2] - s.offset[2]); best = 0.0
        for sb in s.subs:
            if sb.lod != lod or re.search("tire|emblem", sb.name, re.I):
                continue
            i = np.asarray(sb.indices, np.int64); i = i[i < pool.count]
            if len(i):
                best = max(best, float(r[i].max()))
        return best
    far, near = rim_r(s.lod, 1), rim_r(s.lod0, 0)
    if not far or not near or far / near - 1 < tol:          # only grow: smaller LOD0 rims (deep dish) look right
        return 1.0
    k = far / near
    p1, p0 = _world(s, s.lod), _world(s, s.lod0)
    o = np.asarray(s.offset, np.float64)
    p0[:, 1:] = (p0[:, 1:] - o[1:]) * k + o[1:]
    bmax = np.maximum(np.abs(np.vstack([p1, p0]) - o).max(0), 1e-3) * 1.0005
    for pool, P in ((s.lod, p1), (s.lod0, p0)):
        v = pool.vertices().copy(); v[:, :8] = _encode_pos(P, s.offset, bmax); pool.data = v.tobytes()
    s.bmin, s.bmax = list(-bmax), list(bmax)
    if hasattr(s, "fraw"):
        del s.fraw
    return k


def fit_wheel_to_tyre(c: fc.Carbin, tyre_radius: float, tol: float = 0.03) -> float:
    """Scale a wheel model radially (around the axle, width kept) so its LOD1 tyre matches the car's database tyre
    radius, as FH1's own models do; header floats 15 (LOD1 rim) and 17 (LOD1 outer radius) follow. Returns the
    scale applied (1.0 = within tol, left alone)."""
    s = c.sections[0]
    if not s.lod.count:
        return 1.0
    P = _world(s, s.lod); r = np.hypot(P[:, 1] - s.offset[1], P[:, 2] - s.offset[2]); model = 0.0
    for sb in s.subs:
        if sb.lod != 1 or not re.search("tire", sb.name, re.I):
            continue
        i = np.asarray(sb.indices, np.int64); i = i[i < s.lod.count]
        if len(i):
            model = max(model, float(r[i].max()))
    if not model or abs(tyre_radius / model - 1) < tol or not 0.8 < tyre_radius / model < 1.25:
        return 1.0
    k = tyre_radius / model
    o = np.asarray(s.offset, np.float64)
    pools = [p for p in (s.lod, s.lod0) if p.count]
    moved = []
    for pool in pools:
        Q = _world(s, pool)
        Q[:, 1:] = (Q[:, 1:] - o[1:]) * k + o[1:]
        moved.append(Q)
    bmax = np.maximum(np.abs(np.vstack(moved) - o).max(0), 1e-3) * 1.0005
    for pool, Q in zip(pools, moved):
        v = pool.vertices().copy(); v[:, :8] = _encode_pos(Q, s.offset, bmax); pool.data = v.tobytes()
    s.bmin, s.bmax = list(-bmax), list(bmax)
    if hasattr(s, "fraw"):
        del s.fraw
    h = bytearray(c.header)
    for idx in (15, 17):
        struct.pack_into(">f", h, idx * 4, struct.unpack_from(">f", h, idx * 4)[0] * k)
    c.header = bytes(h)
    return k


RIM_LIP = 1.088          # median of (modelled rim radius incl. lip) / (database rim radius) over the whole pack, both LODs


def shrink_wheel_lod0(c: fc.Carbin, db_rim_radius: float, tol: float = 0.03) -> float:
    """Some FM4 wheels have a close-up (LOD0) rim clearly bigger than both their race (LOD1) rim and the rim size the
    database gives (menus / garage show bigger wheels than the race does). Scale LOD0 radially (around the axle, X kept)
    down to the usual size for that rim (RIM_LIP x database rim), never below the LOD1 rim - matching LOD1 outright
    made the rims look too small in testing. Returns the scale applied (1.0 = left alone)."""
    s = c.sections[0]
    if not s.lod.count or not s.lod0.count or not db_rim_radius:
        return 1.0
    far, near = wheel_rim_radius(c, 1), wheel_rim_radius(c, 0)
    typical = RIM_LIP * db_rim_radius
    if not far or not near or near < far * (1 + tol) or near < typical * (1 + tol):
        return 1.0
    k = max(far, typical) / near
    p1, p0 = _world(s, s.lod), _world(s, s.lod0)
    o = np.asarray(s.offset, np.float64)
    p0[:, 1:] = (p0[:, 1:] - o[1:]) * k + o[1:]
    bmax = np.maximum(np.abs(np.vstack([p1, p0]) - o).max(0), 1e-3) * 1.0005
    for pool, P in ((s.lod, p1), (s.lod0, p0)):
        v = pool.vertices().copy(); v[:, :8] = _encode_pos(P, s.offset, bmax); pool.data = v.tobytes()
    s.bmin, s.bmax = list(-bmax), list(bmax)
    if hasattr(s, "fraw"):
        del s.fraw
    return k


def wheel_rim_radius(c: fc.Carbin, lod: int = 0) -> float:
    """Outer rim radius (lip included; tyre, blur and emblem parts left out) of a wheel model at one LOD."""
    s = c.sections[0]
    pool = s.lod0 if lod == 0 else s.lod
    if not pool.count:
        return 0.0
    P = _world(s, pool); r = np.hypot(P[:, 1] - s.offset[1], P[:, 2] - s.offset[2]); best = 0.0
    for sb in s.subs:
        if sb.lod != lod or re.search("tire|blur|emblem", sb.name, re.I):
            continue
        i = np.asarray(sb.indices, np.int64); i = i[i < pool.count]
        if len(i):
            best = max(best, float(r[i].max()))
    return best


def draw_lists(header: bytes):
    """-> (offset of the D block, [arrays of (section<<16 | sub)])  (2 arrays per LOD: transparent, opaque)."""
    u = lambda o: struct.unpack_from(">I", header, o)[0]
    n = u(0x154); base = 0x15C + 32 * n; ex = u(base + 8)
    d0 = base + 0x10 + ex * EXHAUST_ENTRY + 0x340
    p = d0 + 4; arrays = []
    for _ in range(u(d0) * 2):
        k = u(p); arrays.append(list(struct.unpack_from(f">{k}I", header, p + 4))); p += 4 + 4 * k
    return d0, arrays, p


def set_draw_lists(header: bytes, arrays) -> bytes:
    d0, _, end = draw_lists(header)
    blob = struct.pack(">I", len(arrays) // 2) + b"".join(struct.pack(f">I{len(a)}I", len(a), *a) for a in arrays)
    return header[:d0] + blob + header[end:]


def merge_into(dst: fc.Carbin, dst_name: str, src_sec: fc.Section, keys: KeyGen) -> int:
    """Append src_sec's LOD0 geometry to dst's section dst_name (also LOD0) and draw it as opaque.
    Returns the number of sub-meshes added."""
    names = [s.name for s in dst.sections]
    i = names.index(dst_name)
    d = dst.sections[i]
    if not d.lod0.count or not src_sec.lod0.count:
        return 0
    pd, ps = _world(d, d.lod0), _world(src_sec, src_sec.lod0)
    allp = np.vstack([pd, ps])
    bmax = np.maximum(np.abs(allp - np.asarray(d.offset)).max(0), 1e-3) * 1.0005
    vd, vs = d.lod0.vertices().copy(), src_sec.lod0.vertices().copy()
    vd[:, :8] = _encode_pos(pd, d.offset, bmax)
    vs[:, :8] = _encode_pos(ps, d.offset, bmax)
    base = d.lod0.count
    new_subs = []
    for sb in src_sec.subs:
        if sb.lod != 0:
            continue
        nb = copy.deepcopy(sb)
        idx = np.asarray(sb.indices, np.int64)
        restart = 0xFFFF if sb.index_size == 2 else 0x00FFFFFF
        nb.indices = np.where(idx >= restart, 0x00FFFFFF, idx + base).astype(np.uint32)
        nb.index_size = 4
        new_subs.append(nb)
    first = len(d.subs)
    d.subs = d.subs + new_subs
    d.lod0 = fc.Pool(base + src_sec.lod0.count, 28, [1, keys()], vd.tobytes() + vs.tobytes())
    d.bmin, d.bmax = list(-bmax), list(bmax)
    if hasattr(d, "fraw"):
        del d.fraw
    _, arrays, _ = draw_lists(dst.header)
    arrays[1] = arrays[1] + [(i << 16) | (first + k) for k in range(len(new_subs))]
    dst.header = set_draw_lists(dst.header, arrays)
    return len(new_subs)


def engine_through_hood(lod0: fc.Carbin, cockpit: fc.Carbin) -> list[fc.Section]:
    """Exhaust/engine sections in the LOD0 body that overlap the hood and rise above it."""
    hoods = [s for s in cockpit.sections if s.name.lower().startswith("hood") and s.lod0.count]
    if not hoods:
        return []
    hp = _world(hoods[0], hoods[0].lod0)
    hmin, hmax = hp.min(0), hp.max(0)
    out = []
    for s in sorted(lod0.sections, key=lambda s: (not s.name.lower().endswith("a"), s.name)):
        if not s.name.lower().startswith("exhaust") or not s.lod0.count:
            continue
        p = _world(s, s.lod0)
        inside = np.all((p > hmin - 0.05) & (p < hmax + 0.05), axis=1)   # a tailpipe never sits in the hood box
        if inside.mean() > 0.2:
            out.append(s)
            break                                        # one engine is enough (variants are copies)
    return out


def lights_of(fh1_main: bytes) -> tuple[bytes, int]:
    """Light records from an FH1 main carbin header."""
    h = fc.parse(fh1_main).header
    n = struct.unpack_from(">I", h, 0x154)[0]
    return h[0x158:0x158 + 32 * n], n
