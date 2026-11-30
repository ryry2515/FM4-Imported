"""
fh6_geometry.py - put FH6 car geometry straight into working FH1 carbins.

The FH1 carbin we already build (header, lights, exhaust emitters, section list) is kept as the
structure; every section the FH6 car has a part for gets that part's FH6 geometry instead, at
every LOD (main carbin: FH6 LOD1-5, _lod0 and _cockpit: FH6 LOD0). Afterwards the header's
per-LOD draw lists are regenerated, because the sub-mesh lists of the replaced sections change.

Sub-mesh names are FH1 library material names, so FH6 materials are mapped onto the names the
template carbin already uses (the textures in the package are keyed by those names).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import numpy as np

import fh1_build as fb
import fh1_carbin as fc
import fm4_to_fh1 as cv
from fh6_to_fh1 import FH6ContainerReader

# FH6 material (lower-case base name) -> FH1 material candidates, first one the template has wins.
MATERIAL_CANDIDATES: list[tuple[str, list[str]]] = [
    (r"carpaint|backfacing|^paint", ["body"]),
    (r"windsheild|windshield|gls_window|defrost", ["window", "glass"]),
    (r"blkglass|blackglass|darkglass|gls_edge|blackout", ["black_glass", "window"]),
    (r"red", ["detail_glass_red", "lights_glass"]),
    (r"orange|amber", ["detail_glass_amber", "lights_glass"]),
    (r"revers", ["reverse_light_lod0", "reverse_light", "tail_light_lod0", "tail_light"]),
    (r"brake|tail|chmsl", ["tail_light_lod0", "tail_light", "detail_glass_red"]),
    (r"^hl|headlight|bulb|^drl", ["head_light", "textured_reflector"]),
    (r"gls|glass", ["detail_glass_clear", "glass"]),
    (r"reflector|bucket|ridges", ["textured_reflector", "chrome"]),
    (r"mirrorleft", ["mirrorLeft", "chrome"]), (r"mirrorright", ["mirrorRight", "chrome"]),
    (r"chrome|alum|polished|pipe|bronze|nickel|silver", ["chrome"]),
    (r"badge|emblem|logo|symbol", ["emblem", "badge", "chrome"]),
    (r"needle", ["gauge_needle", "plastic"]),
    (r"gauge|digital|screen", ["gauge", "gauges", "plastic"]),
    (r"rubber|tire|tyre", ["rubber_trim", "black"]),
    (r"steel|undercarriage|oil|engine|metal", ["undercarriage", "misc", "black"]),
    (r"carbon", ["carbon_fiber", "black"]),
    (r"leather|fabric|cloth|stitch|carpet|seat", ["leather", "fabric", "plastic"]),
    (r"^frame", ["frame", "black"]),
    (r"plastic|blk", ["plastic2", "plastic", "black"]),
]


def map_material(fh6_mat: str, available: set[str], interior: bool) -> str:
    base = re.sub(r"^id\d+_", "", fh6_mat.split("|", 1)[0].lower())
    for pat, cands in MATERIAL_CANDIDATES:
        if re.search(pat, base):
            if interior and cands[0] == "plastic2":
                cands = ["plastic"] + cands
            for c in cands:
                if c in available:
                    return c
    for c in (("plastic", "black") if interior else ("black", "plastic2")):
        if c in available:
            return c
    return sorted(available)[0]


def carbin_materials(c: fc.Carbin) -> set[str]:
    return {sb.name for s in c.sections for sb in s.subs}


def transparent_materials(c: fc.Carbin) -> set[str]:
    """Materials the template draws in the transparent lists more often than in the opaque ones."""
    _, arrays, _ = cv.draw_lists(c.header)
    half = len(arrays) // 2
    t, o = Counter(), Counter()
    for ai, a in enumerate(arrays):
        for e in a:
            s, k = e >> 16, e & 0xFFFF
            if s < len(c.sections) and k < len(c.sections[s].subs):
                (t if ai < half else o)[c.sections[s].subs[k].name] += 1
    return {m for m in t if t[m] > o[m]}


def regenerate_draw_lists(new: fc.Carbin, old: fc.Carbin, transparent: set[str], untouched: set[str]) -> None:
    """Rebuild the per-LOD (transparent, opaque) lists for the new sub-mesh lists.

    untouched sections (still the template's own geometry) keep their exact template entries. A replaced
    section is drawn at a LOD only if the template drew it there (upgrade variants stay hidden)."""
    _, arrays, _ = cv.draw_lists(old.header)
    half = len(arrays) // 2
    valid = lambda e: (e >> 16) < len(old.sections) and (e & 0xFFFF) < len(old.sections[e >> 16].subs)
    out = []
    for ai, a in enumerate(arrays):
        pair = arrays[ai % half] + arrays[half + ai % half]
        lods = Counter(old.sections[e >> 16].subs[e & 0xFFFF].lod for e in pair if valid(e))
        lod = lods.most_common(1)[0][0] if lods else (0 if half == 1 else ai % half + 1)
        want_t = ai < half
        lst = [e for e in a if valid(e) and old.sections[e >> 16].name in untouched]
        for si in sorted({e >> 16 for e in pair if valid(e)}):
            if new.sections[si].name in untouched:
                continue
            for k, sb in enumerate(new.sections[si].subs):
                if sb.lod == lod and (sb.name in transparent) == want_t:
                    lst.append((si << 16) | k)
        out.append(lst)
    new.header = cv.set_draw_lists(new.header, out)


WINDOW_SECTION = re.compile(r"^glass(F|R|LF|RF|LR|RR)$", re.I)
INTERIOR_SECTIONS = ("interior", "seatl", "seatr", "steering_wheel", "dash", "gauge")


def fh6_pieces(reader: FH6ContainerReader, lod_bits: dict[int, int], available: set[str]) -> list[tuple[fb.Piece, str]]:
    """-> [(piece, FH6 part name)]. lod_bits: {fh1 lod: fh6 lod mask bit}. Materials are mapped to `available` names."""
    members = [m for m in reader.stock_parts(("body",)) if "__" not in Path(m).stem]
    members += reader.variant_parts()
    out = []
    for lod, bit in lod_bits.items():
        meshes = reader.read_members(members, bit)
        for m in meshes:
            part, mat = (m.name.split(":", 2) + [""])[:2]
            ps = fb.pieces_from_fh6([m], lod)
            for p in ps:
                inter = p.section.lower().startswith(INTERIOR_SECTIONS)
                p.material = map_material(mat, available, inter)
                if WINDOW_SECTION.match(p.section) and p.material in ("detail_glass_clear", "glass") and "window" in available:
                    p.material = "window"                     # car windows, not lamp glass
                out.append((p, part))
    return out


def surface_samples(world: np.ndarray, tris: np.ndarray, uv: np.ndarray, spacing: float = 0.01, cap: int = 60):
    """Points spread over every triangle (barycentric grid, ~`spacing` apart) with interpolated uv.
    Matching against these instead of triangle centres keeps big template triangles (glass, panels)
    from losing to small dense ones next to them (black glass bands, trim)."""
    P = world[tris]                                             # (T,3,3)
    edge = np.max(np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2), axis=1)
    n = np.clip(np.ceil(edge / spacing).astype(int), 1, cap)
    pts, uvs, owner = [], [], []
    for k in np.unique(n):
        sel = np.where(n == k)[0]
        i, j = np.mgrid[0:k + 1, 0:k + 1]
        m = (i + j) <= k
        bary = np.stack([i[m], j[m], k - i[m] - j[m]], 1).astype(np.float64) / k          # (S,3)
        pts.append(np.einsum("sk,tkc->tsc", bary, P[sel]).reshape(-1, 3))
        uvs.append(np.einsum("sk,tkc->tsc", bary, uv[tris[sel]]).reshape(-1, 2))
        owner.append(np.repeat(sel, len(bary)))
    return np.vstack(pts), np.vstack(uvs), np.concatenate(owner)


LIVERY_PARTS = re.compile(r"^(hood|roof)", re.I)       # FH6 parts that carry the paint livery (rest = plain paint)
PAINT = "body"


class AtlasSource:
    """What the template carbin draws where: per-surface material and atlas uv0, by LOD.

    uv0 indexes the car's baked atlas. A sub's transform (off_u, scale_u, off_v, scale_v) with scale ~0
    means the material reads one swatch texel; otherwise the vertices carry real atlas UVs."""

    MATCH = 0.012                                   # metres: closer than this = same surface as the template

    def __init__(self, cs: list[fc.Carbin], pool: str):
        self.cs, self.pool, self.cache = cs, pool, {}
        self.matched = self.total = 0
        sw, textured = {}, set()
        for s in (s for c in cs for s in c.sections):
            for sb in s.subs:
                ou, su, ov, sv = sb.uvxf[:4]
                if abs(su) < 0.01 and abs(sv) < 0.01:
                    sw.setdefault(sb.name, Counter())[(round(ou + su / 2, 5), round(ov + sv / 2, 5))] += 1
                else:
                    textured.add(sb.name)
        self.swatch = {m: cnt.most_common(1)[0][0] for m, cnt in sw.items()}
        self.textured = textured

    def _lod(self, lod: int):
        if lod in self.cache:
            return self.cache[lod]
        from scipy.spatial import cKDTree
        spos, smat, suv = [], [], []
        mats = []
        has_lod = any(x.lod == lod for c in self.cs for t in c.sections for x in t.subs)
        for s in (s for c in self.cs for s in c.sections):
            pool = s.lod if self.pool == "lod" else s.lod0
            subs = [sb for sb in s.subs if sb.lod == lod] or ([] if has_lod else s.subs)
            if not subs or pool.count == 0:
                continue
            world = cv._world(s, pool)
            raw0 = np.ascontiguousarray(pool.vertices()[:, 8:12]).view(">u2").reshape(-1, 2) / 65535.0
            for sb in subs:
                restart = 0xFFFF if sb.index_size == 2 else 0x00FFFFFF
                idx = np.asarray(sb.indices, np.int64)
                tris = fc.strip_to_list(idx, restart) if sb.index_type == 6 else idx[: len(idx) // 3 * 3].reshape(-1, 3)
                tris = np.asarray(tris, np.int64).reshape(-1, 3)
                tris = tris[(tris < pool.count).all(1)]
                if not len(tris):
                    continue
                if sb.name not in mats:
                    mats.append(sb.name)
                ou, su, ov, sv = sb.uvxf[:4]
                uv = np.column_stack([raw0[:, 0] * su + ou, raw0[:, 1] * sv + ov])
                pts, puv, _ = surface_samples(world, tris, uv)
                spos.append(pts); suv.append(puv); smat.append(np.full(len(pts), mats.index(sb.name)))
        if not spos:
            self.cache[lod] = None
            return None
        d = dict(mats=mats, tree=cKDTree(np.vstack(spos)), smat=np.concatenate(smat),
                 spos=np.vstack(spos), suv=np.vstack(suv), mtree={})
        self.cache[lod] = d
        return d

    def _mtree(self, d, mi):
        if mi not in d["mtree"]:
            from scipy.spatial import cKDTree
            sel = d["smat"] == mi
            d["mtree"][mi] = (cKDTree(d["spos"][sel]), d["suv"][sel])
        return d["mtree"][mi]

    def apply(self, p: fb.Piece, part: str = "") -> list[fb.Piece]:
        """Split a piece by the template material under each triangle and give it matching atlas uv0."""
        d = self._lod(p.lod)
        groups = {}
        if d is not None:
            # a triangle's material = the template material most of its corners + centre sit on
            P = p.pos[p.tris]
            q = np.concatenate([P.mean(1)[:, None], P * 0.9 + P.mean(1)[:, None] * 0.1], 1)   # (T,4,3)
            dist, si = d["tree"].query(q.reshape(-1, 3))
            m = np.where(dist < self.MATCH, d["smat"][si], -1).reshape(-1, 4)
            mat_of = np.array([np.bincount(r[r >= 0]).argmax() if (r >= 0).sum() >= 2 else -1 for r in m])
            self.matched += int((mat_of >= 0).sum()); self.total += len(mat_of)
            for mi in np.unique(mat_of):
                groups[int(mi)] = p.tris[mat_of == mi]
        else:
            groups[-1] = p.tris
        out = []
        for mi, tris in groups.items():
            mat = d["mats"][mi] if mi >= 0 else p.material
            uv0 = self._uv0(d, mat, p.pos, part)
            out.append(fb.Piece(p.section, mat, p.lod, p.pos, p.nrm, uv0, p.uv1, tris))
        return out

    def _uv0(self, d, mat, pos, part):
        plain = mat not in self.textured or (mat == PAINT and not LIVERY_PARTS.match(part))
        if plain or d is None or mat not in d["mats"]:
            u, v = self.swatch.get(mat, (0.5, 0.5))
            return np.tile(np.array([u, v], np.float32), (len(pos), 1))
        tree, uv = self._mtree(d, d["mats"].index(mat))
        _, vi = tree.query(pos)
        return uv[vi].astype(np.float32)


ENGINE_RULE =(r"^engine_a$|^engine_a\|", "hooda")


def replace_geometry(data: bytes, reader: FH6ContainerReader, kind: str, seed: int,
                     partners: list[bytes] = ()) -> tuple[bytes, dict]:
    """kind: 'main' (LOD1-5), 'lod0' or 'cockpit' (LOD0). partners: the template's other LOD0 file
    (the engine, hood etc. may be drawn from _lod0 in the template but from _cockpit here)."""
    old = fc.parse(data)
    avail = carbin_materials(old)
    transp = transparent_materials(old)
    if kind == "main":
        lods = sorted({sb.lod for s in old.sections for sb in s.subs if sb.lod > 0}) or [1]
        bits = {l: 1 << (l + 1) for l in lods}
        pool = "lod"
    else:
        bits, pool = {0: 1 << 1}, "lod0"
    pieces = fh6_pieces(reader, bits, avail)
    dropped = Counter()
    if kind != "main":
        # _lod0 and _cockpit each own only some parts (the cockpit carbin has hood/glass/mirrors/interior,
        # _lod0 the rest); a part with no section of its family here is drawn by the other file.
        names = [s.name for s in old.sections]
        keep = []
        for p, part in pieces:
            if p.section != "?" and fb._family_match(p.section, names):
                keep.append((p, part))
            else:
                dropped[p.section] += 1
        pieces = keep
    atlas = AtlasSource([old] + [fc.parse(b) for b in partners], pool)
    pieces = [q for p, part in pieces for q in atlas.apply(p, part)]
    sh = fb.SHModel(old)
    new, report = fb.build_carbin(old, pieces, pool, sh, seed=seed)
    report["dropped_not_in_this_file"] = dict(dropped)
    report["template_surface_match"] = round(atlas.matched / max(atlas.total, 1), 3)
    regenerate_draw_lists(new, old, transp, set(report["from_donor"]))
    return fc.build(new), report


if fb.SECTION_RULES[0] != ENGINE_RULE:
    fb.SECTION_RULES.insert(0, ENGINE_RULE)
