"""
fh1_build.py - turn decoded FH6 meshes into FH1 .carbin files, using an FH1 car as template.

Template approach: the donor carbin's header, footer, section list/order, section pivots and
per-section constants are kept (the header references sections by position), and every
section's geometry is replaced with FH6 geometry routed to it by name rules.

Verified encodings (against NIS_370Z_10 from uDLC, 99 vertex pools, 0.04 mm max error):
  position  : local = pos - section.offset; v = local / |bmax|; xyz = v/|v| (SNORM16), w = |v|
  bounds    : bmin = -bmax (symmetric half extents)
  frame     : SNORM16 quaternion q; rows of rot(q) = [normal, tangent(+dP/du), bitangent]
              (decoder: normal = [1-2(y2+z2), 2(xy+wz), 2(xz-wy)])
  uv        : UNORM16, final = raw*scale + offset with (off_u, scale_u, off_v, scale_v) per sub
  tail      : 4 SH/AO bytes, fitted per vertex from donor data (linear in the normal)
  indices   : triangle strips (type 6), 32-bit, restart 0x00FFFFFF
  axes      : FH6 (x, y, z) -> FH1 (x, y, -z)  (left = -x in both; front is +z in FH6, -z in FH1)
"""

from __future__ import annotations

import copy
import dataclasses
import random
import re
import struct
from dataclasses import dataclass

import numpy as np

import fh1_carbin as fc

RESTART = 0x00FFFFFF

# ---------------------------------------------------------------------------
# routing rules  (first match wins; matched against "part|qualifier" lower-case)
# ---------------------------------------------------------------------------

SECTION_RULES: list[tuple[str, str]] = [
    (r"\|seatl_a", "seatL"), (r"\|seatr_a", "seatR"), (r"^seat(?!belt)", "seatL"),
    (r"^steeringwheel", "steering_wheel"),
    (r"^bumperf(badge)?_a|^grille_a", "bumperFa"),
    (r"^bumperf(badge)?_b", "bumperFb"), (r"^bumperf(badge)?_c", "bumperFc"),
    (r"^bumperf_race", "bumperFrace"),
    (r"^bumperr(badge)?_a|^plate.*_a$|^platelight.*_a", "bumperRa"),
    (r"^bumperr(badge)?_b|^plate.*_b$|^platelight.*_b", "bumperRb"),
    (r"^bumperr(badge)?_c|^plate.*_c$", "bumperRc"),
    (r"^hood", "hooda"),
    (r"^lensltl", "taillightL"), (r"^lensrtl", "taillightR"),
    (r"^foglight|^bumperfsidemarker", "bumperFa"), (r"^bumperrsidemarker", "bumperRa"),
    (r"^wing_a", "winga"),
    (r"^glasslfl", "glassLF"), (r"^glassrfl", "glassRF"),
    (r"^pillartrim|^parcelshelf|^speakerdoor", "interior"),
    (r"^roof", "body"),
    (r"^trunk_a|^trunkliner|chmsl", "trunk"),
    (r"^skirtl_a", "skirtLa"), (r"^skirtr_a", "skirtRa"),
    (r"^skirtl_b", "skirtLb"), (r"^skirtr_b", "skirtRb"),
    (r"^skirtl_c", "skirtLc"), (r"^skirtr_c", "skirtRc"),
    (r"^wingmirrorl", "mirrorL"), (r"^wingmirrorr", "mirrorR"),
    (r"^glassf_a", "glassF"), (r"^glassr_a", "glassR"),
    (r"^glasslf$", "glassLF"), (r"^glassrf$", "glassRF"),
    (r"^glasslr$", "glassLR"), (r"^glassrr$", "glassRR"),
    (r"^glasslhl", "glassLHL"), (r"^glassrhl", "glassRHL"),
    (r"^glassltl", "glassLTL"), (r"^glassrtl", "glassRTL"),
    (r"^headlightl", "headlightL"), (r"^headlightr", "headlightR"),
    (r"^taillightl", "taillightL"), (r"^taillightr", "taillightR"),
    (r"^exhaust", "exhaust*"),                      # split by side below
    (r"^bumperframer", "bumperFrameR"), (r"^bumperframef", "bumperFrameF"),
    (r"^undercarriage|^controlarm|^enginebay|^trunkbay", "undercarriagea"),
    (r"^wing_b", "wingb"), (r"^wing_c", "wingc"), (r"^wing_race", "wingrace"),
    (r"^rollcage", "cagerace"),
    (r"^interior_|^seatbelt|^dash|^centerconsole|^centerstack|^steeringcolumn|^gauge|^floor"
     r"|^pedals|^speakers|^overheadconsole|^doorcard|^doorsill|^glass.*int", "interior"),
    (r"^body|^fenders|^door|^sidemarkers|^wipers", "body"),
]

MATERIAL_RULES: list[tuple[str, str]] = [
    (r"carpaint|backfacing", "body"),
    (r"windsheild|gls_window|defrost", "window"),
    (r"blkglass|blackglass|blackout", "black_glass"),
    (r"^hl_hb|hl_bulb|hlbulb|lightbulb", "hidhead"),
    (r"^drl", "drlwhite"),
    (r"turn", "indicator_*"),                       # side resolved by x
    (r"revers", "reverse_light"),
    (r"brake|hl_br|runninglight|^hl$", "taillight2S"),
    (r"^fog", "fogred"),
    (r"gls_red|redclear|redopaque", "detail_glass_red"),
    (r"^gls_|glass", "glass"),
    (r"reflector|ridges", "textured_reflector"),
    (r"chrome|alum|polished|tailpipe", "chrome"),
    (r"badge|emblem|logo|symbols", "badge"),
    (r"rubber", "rubber_trim"),
    (r"undercarriage|oil_pan|dranplug|painted_allum|steel", "undercarriage"),
    (r"carbon", "carbon_fiber"),
    (r"leather|fabric|stitch|carpet|interior|gauge|digital|needle|speaker", "interior"),
    (r"^frame", "frame"),
    (r"mirrorleft", "mirrorLeft"), (r"mirrorright", "mirrorRight"),
    (r"plate", "matte_colors"),
    (r"plastic|paint|black|metal", "black"),
]


def route_section(part: str, mat: str) -> str | None:
    key = part.lower() + ("|" + mat.split("|", 1)[1].lower() if "|" in mat else "")
    for pat, sec in SECTION_RULES:
        if re.search(pat, key):
            return sec
    return None


def route_material(mat: str, section: str) -> str:
    base = mat.split("|", 1)[0].lower()
    base = re.sub(r"^id\d+_", "", base)
    if section in ("interior", "seatL", "seatR", "steering_wheel"):
        return "interior"
    for pat, out in MATERIAL_RULES:
        if re.search(pat, base):
            return out
    return "black"


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

@dataclass
class Piece:
    section: str
    material: str
    lod: int
    pos: np.ndarray       # FH1 space
    nrm: np.ndarray
    uv0: np.ndarray
    uv1: np.ndarray
    tris: np.ndarray


def fh6_to_fh1_space(pos, nrm, tris):
    f = np.array([1.0, 1.0, -1.0], np.float32)
    return pos * f, nrm * f, tris[:, ::-1].copy()   # reflection -> reverse winding


def pieces_from_fh6(meshes, lod: int, uv1_by_mesh=None) -> list[Piece]:
    out = []
    for m in meshes:
        part, mat, _ = (m.name.split(":", 2) + ["", ""])[:3]
        sec = route_section(part, mat) or "?"          # "?" = place by position later
        pos, nrm, tris = fh6_to_fh1_space(m.positions, m.normals, m.indices.astype(np.int64))
        fm = route_material(mat, sec)
        uv1 = m.uvs if uv1_by_mesh is None else uv1_by_mesh.get(id(m), m.uvs)
        skirt = re.match(r"skirt[LR](.*)$", sec)
        if sec in ("exhaust*", "seatL", "seatR") or fm == "indicator_*" or skirt:
            # split by side: FH1 left = -x
            side = np.sign(pos[tris].mean(1)[:, 0])
            for sgn, tag in ((-1, "L"), (1, "R")):
                sel = tris[side == sgn] if sgn < 0 else tris[side >= 0]
                if not len(sel):
                    continue
                s2 = (f"exhaust{tag}a" if sec == "exhaust*" else
                      f"seat{tag}" if sec.startswith("seat") else
                      f"skirt{tag}{skirt.group(1)}" if skirt else sec)
                m2 = ("indicator_left" if tag == "L" else "indicator_right") if fm == "indicator_*" else fm
                out.append(Piece(s2, m2, lod, pos, nrm, m.uvs, uv1, sel))
            continue
        out.append(Piece(sec, fm, lod, pos, nrm, m.uvs, uv1, tris))
    return out


# ---------------------------------------------------------------------------
# resolving rule targets against the donor's real section names
# ---------------------------------------------------------------------------

VARIANT_RE = re.compile(r"^(?P<root>.+?)(?P<var>a|b|c|d|e|race)$")


def _is_variant(name: str) -> bool:
    m = VARIANT_RE.match(name)
    return bool(m) and m.group("var") != "a" and len(m.group("root")) > 2


def _family_match(target: str, names: list[str]) -> str | None:
    low = {n.lower(): n for n in names}
    t = target.lower()
    if t in low:
        return low[t]
    m = re.match(r"exhaust([lr])a?$", t)
    if m:                                   # side-split exhaust onto whatever the donor has
        side = m.group(1)
        for cand in (f"exhaust{side}a", f"exhaust{side}", "exhausta", "exhaust"):
            if cand in low:
                return low[cand]
        ex = sorted(n for n in names if n.lower().startswith("exhaust") and not _is_variant(n))
        return ex[0] if ex else None
    mm = VARIANT_RE.match(t)
    root, var = (mm.group("root"), mm.group("var")) if mm else (t, "")
    for cand in (root + var, root + "a", root, root + "_a"):
        if cand in low:
            return low[cand]
    return None


def _geometric_match(p: "Piece", donor: fc.Carbin, glassy: bool) -> str:
    pts = p.pos[np.unique(p.tris)]
    best, best_score = None, -1.0
    for s in donor.sections:
        n = s.name.lower()
        if _is_variant(s.name) or (n.startswith("glass") != glassy) or n in ("wheel",) or n.startswith(("speed_", "tach_", "fuel_")):
            continue
        o, h = np.asarray(s.offset), np.abs(np.asarray(s.bmax)) + 0.05
        inside = np.all(np.abs(pts - o) <= h, axis=1).mean()
        score = inside - 1e-3 * float(np.prod(h))             # prefer the tighter box on ties
        if score > best_score:
            best, best_score = s.name, score
    if best is None or best_score < 0.3:
        names = {s.name.lower(): s.name for s in donor.sections}
        return names.get("body") or names.get("a_pillar") or donor.sections[0].name
    return best


def resolve_pieces(pieces: list["Piece"], donor: fc.Carbin) -> tuple[list["Piece"], dict]:
    """Rename every piece's section to one that exists in this donor carbin."""
    names = [s.name for s in donor.sections]
    out, moved = [], {}
    for p in pieces:
        tgt = _family_match(p.section, names) if p.section != "?" else None
        if tgt is None:
            tgt = _geometric_match(p, donor, glassy=p.material in ("glass", "window", "black_glass", "detail_glass_red"))
            moved[p.section] = tgt
        out.append(dataclasses.replace(p, section=tgt))
    return out, moved


def _tangents(pos, nrm, uv, tris):
    v0, v1, v2 = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    w0, w1, w2 = uv[tris[:, 0]], uv[tris[:, 1]], uv[tris[:, 2]]
    e1, e2, d1, d2 = v1 - v0, v2 - v0, w1 - w0, w2 - w0
    r = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    r = np.where(np.abs(r) < 1e-12, 1.0, 1.0 / r)[:, None]
    sdir = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r
    tan = np.zeros_like(pos, dtype=np.float64)
    for k in range(3):
        np.add.at(tan, tris[:, k], sdir)
    tan -= nrm * np.sum(nrm * tan, 1, keepdims=True)
    bad = np.linalg.norm(tan, axis=1) < 1e-8
    if bad.any():                                   # any vector perpendicular to n
        alt = np.where(np.abs(nrm[bad, 0:1]) < 0.9, [[1, 0, 0]], [[0, 1, 0]])
        tan[bad] = alt - nrm[bad] * np.sum(nrm[bad] * alt, 1, keepdims=True)
    return tan / np.maximum(np.linalg.norm(tan, axis=1, keepdims=True), 1e-12)


def frame_quaternions(nrm: np.ndarray, tan: np.ndarray) -> np.ndarray:
    """Rows [N, T, B=N x T] -> quaternion (x,y,z,w) such that fc.quat_normal(q) == N."""
    n = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    t = tan - n * np.sum(n * tan, 1, keepdims=True)
    t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
    b = np.cross(n, t)
    M = np.stack([n, t, b], 1)                      # rows
    R = np.transpose(M, (0, 2, 1))                  # standard (column) rotation = M^T
    m00, m01, m02 = R[:, 0, 0], R[:, 0, 1], R[:, 0, 2]
    m10, m11, m12 = R[:, 1, 0], R[:, 1, 1], R[:, 1, 2]
    m20, m21, m22 = R[:, 2, 0], R[:, 2, 1], R[:, 2, 2]
    tr = m00 + m11 + m22
    q = np.zeros((len(n), 4))
    c0 = tr > 0
    s = np.sqrt(np.maximum(tr[c0] + 1.0, 1e-12)) * 2
    q[c0] = np.stack([(m21 - m12)[c0] / s, (m02 - m20)[c0] / s, (m10 - m01)[c0] / s, 0.25 * s], 1)
    c1 = ~c0 & (m00 > m11) & (m00 > m22)
    s = np.sqrt(np.maximum(1.0 + m00[c1] - m11[c1] - m22[c1], 1e-12)) * 2
    q[c1] = np.stack([0.25 * s, (m01 + m10)[c1] / s, (m02 + m20)[c1] / s, (m21 - m12)[c1] / s], 1)
    c2 = ~c0 & ~c1 & (m11 > m22)
    s = np.sqrt(np.maximum(1.0 + m11[c2] - m00[c2] - m22[c2], 1e-12)) * 2
    q[c2] = np.stack([(m01 + m10)[c2] / s, 0.25 * s, (m12 + m21)[c2] / s, (m02 - m20)[c2] / s], 1)
    c3 = ~c0 & ~c1 & ~c2
    s = np.sqrt(np.maximum(1.0 + m22[c3] - m00[c3] - m11[c3], 1e-12)) * 2
    q[c3] = np.stack([(m02 + m20)[c3] / s, (m12 + m21)[c3] / s, 0.25 * s, (m10 - m01)[c3] / s], 1)
    return q / np.linalg.norm(q, axis=1, keepdims=True)


class SHModel:
    """Linear fit of the 4 per-vertex SH/AO bytes as a function of the normal (from donor)."""

    def __init__(self, donor: fc.Carbin):
        X, Y = [], []
        for s in donor.sections:
            for pool in (s.lod, s.lod0):
                if pool.count < 16 or pool.stride < 28:
                    continue
                v = pool.vertices()
                q = np.ascontiguousarray(v[:, 16:24]).view(">i2").reshape(-1, 4).astype(np.float64) / 32767
                X.append(fc.quat_normal(q)); Y.append(v[:, 24:28].astype(np.float64))
        X = np.vstack(X); Y = np.vstack(Y)
        A = np.column_stack([np.ones(len(X)), X])
        self.coef, *_ = np.linalg.lstsq(A, Y, rcond=None)

    def __call__(self, nrm: np.ndarray) -> np.ndarray:
        A = np.column_stack([np.ones(len(nrm)), nrm])
        return np.clip(np.round(A @ self.coef), 0, 255).astype(np.uint8)


def encode_vertices(pos, nrm, uv0, uv1, offset, bmax, sh: SHModel, tris) -> bytes:
    local = pos - np.asarray(offset, np.float64)
    v = local / max(np.linalg.norm(bmax), 1e-9)
    w = np.linalg.norm(v, axis=1)
    xyz = np.where(w[:, None] > 1e-9, v / np.maximum(w[:, None], 1e-12), [[1.0, 0, 0]])
    out = np.zeros((len(pos), 28), np.uint8)
    p4 = np.column_stack([xyz, np.minimum(w, 1.0)])
    out[:, 0:8] = np.round(np.clip(p4, -1, 1) * 32767).astype(">i2").view(np.uint8).reshape(-1, 8)
    out[:, 8:12] = np.round(np.clip(uv0, 0, 1) * 65535).astype(">u2").view(np.uint8).reshape(-1, 4)
    out[:, 12:16] = np.round(np.clip(uv1, 0, 1) * 65535).astype(">u2").view(np.uint8).reshape(-1, 4)
    q = frame_quaternions(nrm, _tangents(pos, nrm, uv1, tris))   # uv1 = the detail/bump mapping
    out[:, 16:24] = np.round(np.clip(q, -1, 1) * 32767).astype(">i2").view(np.uint8).reshape(-1, 8)
    out[:, 24:28] = sh(nrm)
    return out.tobytes()


def to_strip(tris: np.ndarray) -> np.ndarray:
    """Triangle list -> strip with restarts. Greedy joining of edge-adjacent consecutive tris."""
    out = []
    i, n = 0, len(tris)
    while i < n:
        a, b, c = (int(x) for x in tris[i])
        strip = [a, b, c]
        i += 1
        while i < n:                                # extend while next tri shares the last edge
            p, q = strip[-2], strip[-1]
            t = [int(x) for x in tris[i]]
            # required winding for the next strip triangle (even/odd alternation)
            odd = len(strip) % 2 == 1               # next tri index in strip = len-2
            nxt = None
            for k in range(3):
                x0, x1, x2 = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
                if odd and (x1, x0) == (p, q):      # strip tri (p,q,r) appears as (q,p,r)
                    nxt = x2
                elif not odd and (x0, x1) == (p, q):
                    nxt = x2
                if nxt is not None:
                    break
            if nxt is None:
                break
            strip.append(nxt)
            i += 1
        out += strip + [RESTART]
    return np.array(out[:-1] if out else [], np.uint32)


def orient(pos, nrm, tris):
    """Make each triangle's winding agree with its vertex normals (FH1: cross(b-a,c-a) ~ +n)."""
    fn = np.cross(pos[tris[:, 1]] - pos[tris[:, 0]], pos[tris[:, 2]] - pos[tris[:, 0]])
    vn = nrm[tris].sum(1)
    flip = np.sum(fn * vn, 1) < 0
    tris = tris.copy()
    tris[flip] = tris[flip][:, ::-1]
    return tris


# ---------------------------------------------------------------------------
# carbin assembly
# ---------------------------------------------------------------------------

def _rand_id(rng):
    return rng.randrange(1, 0xFFFFFFFF)


def build_carbin(donor: fc.Carbin, pieces: list[Piece], pool_name: str, sh: SHModel,
                 seed: int = 1) -> tuple[fc.Carbin, dict]:
    """pool_name: 'lod' (main carbin, LOD 1-5) or 'lod0' (_lod0 / cockpit carbins)."""
    rng = random.Random(seed)
    out = copy.deepcopy(donor)
    pieces, moved = resolve_pieces(pieces, donor)
    by_sec: dict[str, list[Piece]] = {}
    for p in pieces:
        by_sec.setdefault(p.section, []).append(p)
    report = {"filled": [], "from_stock": [], "from_donor": [], "placed_by_position": moved}
    sub_tpl = next(sb for s in donor.sections for sb in s.subs)
    keep_donor = set()

    # upgrade variants with no FH6 geometry get a copy of the FH6 stock part
    names_low = {s.name.lower(): s.name for s in donor.sections}
    for sec in donor.sections:
        if sec.name in by_sec or not _is_variant(sec.name):
            continue
        root = VARIANT_RE.match(sec.name).group("root")
        stock = next((names_low[c] for c in (root.lower() + "a", root.lower()) if c in names_low and names_low[c] in by_sec), None)
        if stock:
            by_sec[sec.name] = [dataclasses.replace(p, section=sec.name) for p in by_sec[stock]]
            report["from_stock"].append(sec.name)

    for sec in out.sections:
        mine = by_sec.get(sec.name, [])
        lods_wanted = sorted({sb.lod for sb in sec.subs}) or ([0] if pool_name == "lod0" else [1])
        mine = [p for p in mine if p.lod in lods_wanted] or [p for p in mine]
        if not mine:
            keep_donor.add(sec.name)                # nothing from FH6: keep the donor's own part
            report["from_donor"].append(sec.name)
            continue
        if sec.name not in report["from_stock"]:
            report["filled"].append(sec.name)
        allp = np.vstack([p.pos[np.unique(p.tris)] for p in mine])
        offset = np.array(sec.offset, np.float64)
        bmax = np.maximum(np.abs(allp - offset).max(0), 1e-3) * 1.0005
        sec.bmin, sec.bmax = list(-bmax), list(bmax)

        vbytes, subs, base = [], [], 0
        groups: dict[tuple[int, str], list[Piece]] = {}
        for p in mine:
            groups.setdefault((p.lod, p.material), []).append(p)
        for (lod, mat), ps in sorted(groups.items()):
            idx_all = []
            u1 = np.vstack([p.uv1 for p in ps])
            u1min, u1rng = u1.min(0), np.maximum(np.ptp(u1, 0), 1e-6)
            # uv0 addresses the car's baked atlas (nodamage/lights/interior). Most materials read one swatch
            # texel (scale 0 in the sub's transform); paint, gauges etc. read a real atlas region.
            u0 = np.vstack([p.uv0 for p in ps])
            u0min, u0rng = u0.min(0), np.ptp(u0, 0)
            u0div = np.where(u0rng > 1e-6, u0rng, 1.0)
            u0rng = np.where(u0rng > 1e-6, u0rng, 0.0)
            for p in ps:
                used = np.unique(p.tris)
                remap = np.full(used.max() + 1, -1, np.int64); remap[used] = np.arange(len(used))
                tris = remap[p.tris]
                pos, nrm = p.pos[used].astype(np.float64), p.nrm[used].astype(np.float64)
                tris = orient(pos, nrm, tris)
                uv0 = (p.uv0[used] - u0min) / u0div
                uv1 = (p.uv1[used] - u1min) / u1rng
                vbytes.append(encode_vertices(pos, nrm, uv0, uv1, offset, bmax, sh, tris))
                idx_all.append(tris + base)
                base += len(used)
            sb = copy.deepcopy(sub_tpl)
            sb.name, sb.lod, sb.index_type, sb.index_size = mat, lod, 6, 4
            sb.uvxf = [float(u0min[0]), float(u0rng[0]), float(u0min[1]), float(u0rng[1]), float(u1min[0]), float(u1rng[0]), float(u1min[1]), float(u1rng[1])]
            sb.indices = to_strip(np.vstack(idx_all))
            subs.append(sb)
        data = b"".join(vbytes)
        pool = fc.Pool(base, 28, [1, _rand_id(rng)], data)
        empty = fc.Pool(0, 0, [0], b"")
        if pool_name == "lod":
            sec.lod, sec.lod0 = pool, (sec.lod0 if sec.lod0.count == 0 else empty)
        else:
            sec.lod, sec.lod0 = (sec.lod if sec.lod.count == 0 else empty), pool
        sec.subs = subs
        sec.perms = struct.pack(">I", 0)
        sec.cnt2 = struct.pack(">I", 0)
        sec.streams = [fc.Stream(3, 0, 0, [0], b""), fc.Stream(3, 0, 0, [0], b"")]
        sec.tail5 = sec.tail5[:4] + b"\x00"
        if hasattr(sec, "fraw"):
            del sec.fraw
    for i, sec in enumerate(out.sections):
        if sec.name in keep_donor:
            out.sections[i] = copy.deepcopy(donor.sections[i])
    return out, report


def _degenerate(sec, lod) -> Piece:
    o = np.array(sec.offset, np.float32)
    pos = np.stack([o, o + [1e-3, 0, 0], o + [0, 1e-3, 0]]).astype(np.float32)
    nrm = np.tile([0, 1, 0], (3, 1)).astype(np.float32)
    return Piece(sec.name, "black", lod, pos, nrm, np.zeros((3, 2), np.float32),
                 np.zeros((3, 2), np.float32), np.array([[0, 1, 2]]))
