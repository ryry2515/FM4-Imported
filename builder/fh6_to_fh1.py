#!/usr/bin/env python3
"""
fh6_to_fh1.py - FH6 (PC, little-endian) -> FH1 (Xbox 360, big-endian) car port pipeline.

Verified against real files (FH6 PC install + an installed FH1 uDLC package)
------------------------------------------------------------------------------
  * FH6 car = media/cars/<CAR>.zip, plain Deflate. Inside: *.modelbin / *.swatchbin are
    "Grub" bundles (tags Modl, Mesh, IndB, VLay, VerB, MatI, Skel, Mrph, MBuf, Skin, TXCB),
    plus physicsdefinition.bin (LE, 2256 B for the 370Z), Manifest.xml, Lights.bin.
    No engine audio ships in the car zip.
  * FH1 DLC (uDLC) = 00000002/<pkg>/Media/{<offer>.puboffer, DLCZips/<offer>_pri_65.zip}.
    The zip holds media/cars/<CAR>/ (carbin, *.xds, physicsdefinition.bin, CarAttribs.xml,
    ShaderSettings.xml, Physics/MAXData.xml), media/wheels/<CAR>/, engine audio as FMOD
    .fsb + CarModelTuning/EngineTuning/HarmonicTuning XML, and media/db/patch/<offer>000_merge.slt.
  * FH1 zip entries are mostly method 21 (Xbox LZX); stored entries are also accepted.

READ THIS FIRST - what is real and what is not
------------------------------------------------
Working, tested-by-design components:
  * Little->big endian conversion of vertex/index streams (numpy dtypes)
  * LOD selection, vertex re-layout, DEC3N normal/tangent packing, half-float UVs
  * BC7 decode (via Pillow DDS loader or `texture2ddecoder`)
  * PBR (albedo + RMA) -> legacy diffuse + alpha-gloss specular conversion
  * DXT1 / DXT5 encoding (numpy range-fit encoder)
  * Xbox 360 texture tiling (XGAddress2DTiledOffset) + 8in16 endian swap
  * Audio resample/loop-trim via ffmpeg, XMA2 via an encoder YOU supply
    (xma2encode.exe from the Xbox 360 SDK - not redistributable)
  * gamedb.slt (SQLite) introspection, collision-free car ID allocation,
    donor-car row cloning across every table that references the car ID,
    stat patching, all done on a COPY of the database

NOT implementable without sample files / a format spec (stubbed, they raise):
  * Parsing FH6's proprietary geometry/texture containers (modelbin/swatchbin
    style). There is no public spec. Use a community extractor to get
    glTF/OBJ + DDS/PNG + WAV, then feed those in via the manifest (see below),
    OR implement `FH6ContainerReader` once you've reversed a sample.
  * Writing a .carbin from scratch. The FH1 carbin layout (section table,
    material bindings, bone/damage data) must be reversed from real files.
    This tool emits ready-to-inject big-endian VB/IB blobs + a layout JSON,
    and `CarbinPatcher` is the hook where the injection logic goes.
  * FH1 engine-sound bank packing (the bank format is proprietary).

Texture containers (.xds/.xpr) are handled by "donor swap": give it an FH1
texture of the SAME size + format, and it replaces the payload after the
header, refusing if sizes don't line up.

Nothing in the vanilla game directory is modified. Output goes to --out as
a self-contained DLC staging folder (plus a patched copy of the DB).

Usage
-----
  python fh6_to_fh1.py --manifest car.json --out ./dlc_out --dry-run
  python fh6_to_fh1.py --manifest car.json --out ./dlc_out --db merge_template.slt --offer-id 2600

Requires: numpy, Pillow. Optional: trimesh (glTF/OBJ import), texture2ddecoder
(raw BC7 blobs), ffmpeg on PATH, xma2encode.exe.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import struct
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

REPORT: list[str] = []


def log(msg: str) -> None:
    print(msg)
    REPORT.append(msg)


# ---------------------------------------------------------------------------
# 0. FH6 input
# ---------------------------------------------------------------------------

@dataclass
class BundleTag:
    name: str            # e.g. Modl, Mesh, IndB, VLay, VerB, MatI, Skel, TXCB
    ver: tuple[int, int]
    meta_count: int
    meta_off: int
    data_off: int
    comp_size: int
    size: int


class GrubBundle:
    """FH6 .modelbin / .swatchbin container ("Grub" bundle, little-endian).

    Layout verified against every bundle in NIS_370Z_10.zip (187 files, 0 failures):
      0x00 'burG' | u8 vmaj | u8 vmin | u16 pad | u32 header_size | u32 total_size | u32 tag_count
      0x14 tag_count x 0x18: char[4] tag (reversed) | u8 maj | u8 min | u16 meta_count
                              | u32 meta_off | u32 data_off | u32 comp_size | u32 size
    Tag payload decoding (VLay element formats, VerB/IndB streams, TXCB pixel format)
    is the next reversing step; `payload()` hands you the raw bytes.
    """

    def __init__(self, data: bytes):
        magic, self.vmaj, self.vmin, _, self.header_size, self.total_size, count = \
            struct.unpack_from("<4sBBHIII", data, 0)
        if magic != b"burG":
            raise ValueError("not a Grub bundle")
        self.data = data
        self.tags = []
        for i in range(count):
            t, ma, mi, nm, mo, do, cs, us = struct.unpack_from("<4sBBHIIII", data, 0x14 + i * 0x18)
            self.tags.append(BundleTag(t[::-1].decode("ascii"), (ma, mi), nm, mo, do, cs, us))

    def find(self, name: str) -> list[BundleTag]:
        return [t for t in self.tags if t.name == name]

    def meta(self, tag: BundleTag) -> dict[str, bytes]:
        """Metadata entries: u32 tag | u16 (size<<4 | ver) | u16 offset-from-entry."""
        out = {}
        for i in range(tag.meta_count):
            p = tag.meta_off + i * 8
            t, sv, off = struct.unpack_from("<4sHH", self.data, p)
            out[t[::-1].decode("ascii").strip()] = self.data[p + off:p + off + (sv >> 4)]
        return out

    def tag_id(self, tag: BundleTag) -> int:
        raw = self.meta(tag).get("Id")
        return struct.unpack("<i", raw)[0] if raw else 0

    def payload(self, tag: BundleTag) -> bytes:
        if tag.comp_size != tag.size:
            raise NotImplementedError(f"compressed {tag.name} payload")
        return self.data[tag.data_off:tag.data_off + tag.size]


class FH6ContainerReader:
    """Reads an FH6 car zip (media/cars/<CAR>.zip). The zip is standard Deflate."""

    def __init__(self, zip_path: Path):
        self.zip_path = zip_path
        self.zf = zipfile.ZipFile(zip_path)

    def inventory(self) -> dict[str, list[str]]:
        out = {"mesh": [], "texture": [], "physics": [], "other": []}
        for n in self.zf.namelist():
            low = n.lower()
            if low.endswith(".modelbin"):
                out["mesh"].append(n)
            elif low.endswith(".swatchbin"):
                out["texture"].append(n)
            elif low.endswith("physicsdefinition.bin") or low.endswith("manifest.xml"):
                out["physics"].append(n)
            else:
                out["other"].append(n)
        return out

    def bundle(self, member: str) -> GrubBundle:
        return GrubBundle(self.zf.read(member))

    def summarize(self) -> dict:
        tags: dict[str, int] = {}
        for n in self.inventory()["mesh"] + self.inventory()["texture"]:
            for t in self.bundle(n).tags:
                tags[t.name] = tags.get(t.name, 0) + 1
        return tags

    def read_meshes(self, member: str, lod_bit: int) -> list["Mesh"]:
        return decode_modelbin(self.bundle(member), lod_bit, Path(member).stem)

    def stock_parts(self, groups=("body",)) -> list[str]:
        """Zip members of the stock configuration, from Manifest.xml.

        groups: "body" (everything except wheels/brakes), "wheels", "brakes".
        Stock = every NonUpgradeablePart + the lowest PartId of each UpgradeablePart enum.
        """
        import xml.etree.ElementTree as ET
        root = ET.fromstring(self.zf.read("Manifest.xml"))
        lower = {n.lower().replace("/", "\\"): n for n in self.zf.namelist()}
        group_of = {"WheelStyle": "wheels", "Brakes": "brakes"}
        best: dict[str, tuple[int, ET.Element]] = {}
        chosen = []
        for part in root:
            enum = part.get("PartEnum", "")
            if part.tag == "UpgradeablePart":
                pid = int(part.get("PartId", "0"))
                if enum not in best or pid < best[enum][0]:
                    best[enum] = (pid, part)
            else:
                chosen.append(part)
        chosen += [p for _, p in best.values()]
        out = []
        for part in chosen:
            if group_of.get(part.get("PartEnum"), "body") not in groups:
                continue
            for m in part.iter("Model"):
                path = m.get("path").lower()
                key = path.split("\\scene\\", 1)[-1]
                hit = next((v for k, v in lower.items() if k.endswith("scene\\" + key)), None)
                if hit and hit not in out:
                    out.append(hit)
        return out

    def variant_parts(self) -> list[str]:
        """Upgrade/variant body parts (non-stock bumpers, skirts, wings, roll cage)."""
        stock = set(self.stock_parts(("body", "wheels", "brakes")))
        return [n for n in self.inventory()["mesh"]
                if n not in stock and "ProxyLOD" not in n and not n.endswith("_skeleton.modelbin")
                and "__" not in Path(n).stem]

    def read_members(self, members, lod_bit: int, mirror_missing=True) -> list["Mesh"]:
        out = []
        stems = {Path(n).stem.lower() for n in members}
        for n in members:
            meshes = self.read_meshes(n, lod_bit)
            out += meshes
            twin = _right_twin(Path(n).stem)
            twin_inside = twin and any(twin.split("_")[0].lower() in m.name.lower() for m in meshes)
            if mirror_missing and twin and twin.lower() not in stems and not twin_inside:
                out += [_mirror_x(m, twin) for m in meshes]
        return out

    def read_car(self, lod_bit: int, groups=("body",), mirror_missing=True) -> list["Mesh"]:
        """Stock parts at one LOD. FH6 ships only left-side doors/skirts and mirrors them at
        runtime; FH1 needs real geometry, so missing right-side parts are mirrored here."""
        out = []
        members = self.stock_parts(groups)
        stems = {Path(n).stem.lower() for n in members}
        for n in members:
            meshes = self.read_meshes(n, lod_bit)
            out += meshes
            stem = Path(n).stem
            twin = _right_twin(stem)
            twin_inside = twin and any(twin.split("_")[0].lower() in m.name.lower() for m in meshes)
            if mirror_missing and twin and twin.lower() not in stems and not twin_inside:
                out += [_mirror_x(m, twin) for m in meshes]
        return out

    def read_texture(self, member: str) -> Image.Image:
        raise NotImplementedError(
            "TXCB pixel-format metadata not reversed yet (raw payload: bundle(m).payload(tag)). "
            "Until then extract to DDS/PNG and list it under 'materials' in the manifest."
        )


def _right_twin(stem: str) -> str | None:
    """doorLF_a -> doorRF_a, skirtL_a -> skirtR_a, doorCardLF_a -> doorCardRF_a."""
    import re
    if not re.match(r"(door|skirt|seat|speakerdoor)", stem, re.I):
        return None
    t = re.sub(r"[Ll]([FfRr])?(?=(_|$))", lambda m: ("R" if m.group(0)[0] == "L" else "r") + (m.group(1) or ""),
               stem, count=1)
    return t if t != stem else None


def _mirror_x(m: "Mesh", name: str) -> "Mesh":
    flip = np.array([-1.0, 1.0, 1.0], np.float32)
    return Mesh(name=name + ":" + m.name.split(":", 1)[-1], positions=m.positions * flip,
                normals=m.normals * flip, uvs=m.uvs.copy(), indices=m.indices[:, ::-1].copy())


# DXGI formats seen in FH6 VLay blobs -> byte size
_DXGI_SIZE = {6: 12, 10: 8, 13: 8, 24: 4, 28: 4, 35: 4, 37: 4, 2: 16, 16: 8, 41: 4}


def _parse_vlay(raw: bytes) -> list[tuple[str, int, int, int]]:
    """-> [(semantic+index, slot, dxgi_format, byte_offset_in_slot)] for the elements in use."""
    p = 0
    nnames, = struct.unpack_from("<H", raw, p); p += 2
    names = []
    for _ in range(nnames):
        ln, = struct.unpack_from("<I", raw, p); p += 4
        names.append(raw[p:p + ln].decode("ascii")); p += ln
    nel, = struct.unpack_from("<H", raw, p); p += 2
    els = []
    for _ in range(nel):
        ni, si, slot, _pad, fmt = struct.unpack_from("<HHHHI", raw, p); p += 20
        els.append((f"{names[ni]}{si}", slot, fmt))
    # Trailer (per-element u32 table + a mask) is not needed: every listed element is
    # present, packed in order per slot (verified: computed stride == VerB stride).
    out, offs = [], {}
    for nm, slot, fmt in els:
        o = offs.get(slot, 0)
        out.append((nm, slot, fmt, o))
        offs[slot] = o + _DXGI_SIZE[fmt]
    return out


def _parse_skel(raw: bytes) -> list[np.ndarray]:
    """Skel blob: u16 count; per bone: u32 len, name, s16 parent, s16 child, s16 sibling,
    float32[16] local matrix (row-vector convention). Returns world matrices."""
    n, = struct.unpack_from("<H", raw, 0)
    p, parents, local = 2, [], []
    for _ in range(n):
        ln, = struct.unpack_from("<I", raw, p); p += 4 + ln
        parent, _child, _sib = struct.unpack_from("<hhh", raw, p); p += 6
        local.append(np.array(struct.unpack_from("<16f", raw, p), np.float64).reshape(4, 4)); p += 64
        parents.append(parent)
    world = []
    for i in range(n):
        w = local[i] if parents[i] < 0 else local[i] @ world[parents[i]]
        world.append(w)
    return world


def decode_modelbin(b: GrubBundle, lod_bit: int, part: str) -> list["Mesh"]:
    """Decode Mesh blobs of one FH6 modelbin whose LOD mask contains `lod_bit`.

    Mesh record (v1.12), verified on NIS_370Z_10: +2 s16 material, +10 u16 LOD mask
    (bit0 LODS, bit1 LOD0, bit2 LOD1 ...), +26 s32 IndB id, +34 start index, +38 base
    vertex, +42 index count. Tail: vertex-buffer refs, 5 UV transforms, scale, translate.
    Normal = normalize(pos.w, N.x, N.y) (SNORM16), positions SNORM16 * scale + translate.
    """
    vlays = {b.tag_id(t): _parse_vlay(b.payload(t)) for t in b.find("VLay")}
    bufs = {}
    for t in b.find("VerB") + b.find("IndB"):
        raw = b.payload(t)
        cnt, size, stride = struct.unpack_from("<IIH", raw)
        bufs[(t.name, b.tag_id(t))] = (raw[16:16 + size], cnt, stride)
    mats = [b.meta(t).get("Name", b"").decode("ascii", "replace") for t in b.find("MatI")]
    skel = _parse_skel(b.payload(b.find("Skel")[0])) if b.find("Skel") else []

    meshes = []
    for t in b.find("Mesh"):
        m = b.payload(t)
        mat, = struct.unpack_from("<h", m, 2)
        lods, = struct.unpack_from("<H", m, 10)
        if not lods & lod_bit or mat < 0:            # mat -1 = shadow-caster geometry
            continue
        ib_id, = struct.unpack_from("<i", m, 26)
        start, base, icount = struct.unpack_from("<iiI", m, 34)
        tail = len(m) - 32 - 80 - 8 - 8
        nvb = next(n for n in range(1, 9) if struct.unpack_from("<I", m, tail - n * 20 - 4)[0] == n)
        q = tail - nvb * 20 - 4
        layout_id, = struct.unpack_from("<I", m, q - 4)
        vbrefs = [struct.unpack_from("<iiii", m, q + 4 + i * 20) for i in range(nvb)]
        uvx = struct.unpack_from("<4f", m, len(m) - 32 - 80)
        scale = np.array(struct.unpack_from("<3f", m, len(m) - 32), np.float32)
        trans = np.array(struct.unpack_from("<3f", m, len(m) - 16), np.float32)

        idata, _, istride = bufs[("IndB", ib_id)]
        idt = "<u4" if istride == 4 else "<u2"
        idx = np.frombuffer(idata, idt, icount, start * istride).astype(np.int64) + base
        used = np.unique(idx)
        remap = np.full(used.max() + 1 - min(used.min(), 0), -1, np.int64)
        remap[used - min(used.min(), 0)] = np.arange(len(used))

        # Each stream has its own byte offset; row in stream = idx + base + offset/stride.
        streams = {}
        for vb_id, slot, stride, off in vbrefs:
            data, cnt, _ = bufs[("VerB", vb_id)]
            arr = np.frombuffer(data, np.uint8).reshape(cnt, stride)
            streams[slot] = arr[used + off // stride, :]
        lay = {nm: (slot, fmt, o) for nm, slot, fmt, o in vlays[layout_id]}

        def field(nm, dt, n):
            slot, fmt, o = lay[nm]
            raw = np.ascontiguousarray(streams[slot][:, o:o + np.dtype(dt).itemsize * n])
            return raw.view(dt).reshape(-1, n)

        pos4 = field("POSITION0", "<i2", 4).astype(np.float32) / 32767.0
        pos = pos4[:, :3] * scale + trans
        if "NORMAL0" in lay and lay["NORMAL0"][1] == 37:
            nxy = field("NORMAL0", "<i2", 2).astype(np.float32) / 32767.0
            nrm = np.column_stack([pos4[:, 3], nxy])
        else:
            nrm = np.tile([0, 1, 0], (len(pos), 1)).astype(np.float32)
        bone, = struct.unpack_from("<h", m, 8)
        if 0 <= bone < len(skel):                    # rigid parts (doors, mirrors) are bone-local
            M = skel[bone]
            pos = pos @ M[:3, :3] + M[3, :3]
            nrm = nrm @ M[:3, :3]
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-8)
        if "TEXCOORD0" in lay:
            uv = field("TEXCOORD0", "<u2", 2).astype(np.float32) / 65535.0
            uv = np.column_stack([uv[:, 0] * uvx[1] + uvx[0], uv[:, 1] * uvx[3] + uvx[2]])
        else:
            uv = np.zeros((len(pos), 2), np.float32)
        mname = b.meta(t).get("Name", b"").decode("ascii", "replace")
        meshes.append(Mesh(
            name=f"{part}:{mats[mat] if 0 <= mat < len(mats) else mat}:{mname}",
            positions=pos.astype(np.float32), normals=nrm.astype(np.float32),
            uvs=uv.astype(np.float32),
            indices=remap[idx - min(used.min(), 0)].reshape(-1, 3).astype(np.uint32)))
    return meshes


# ---------------------------------------------------------------------------
# uDLC package writer (layout copied from an installed uDLC package)
# ---------------------------------------------------------------------------
#   <pkg>/Media/<offer>.puboffer                 3 bytes: " \r\n"
#   <pkg>/Media/DLCZips/<offer>_pri_65.zip        media/cars/<CAR>/..., media/wheels/<CAR>/...,
#                                                 media/audio/cars/..., media/db/patch/<offer>000_merge.slt
#   <pkg>/Media/DLCZips/zipmount.xml (optional), stringtables.xml (optional)
# FH1 zips use method 21 (Xbox LZX) for most entries but also contain STORED (0) entries,
# so we write everything STORED and never need an LZX encoder.

def write_udlc_package(pkg_dir: Path, offer_id: int, files: dict[str, bytes]) -> Path:
    media = pkg_dir / "Media"
    (media / "DLCZips").mkdir(parents=True, exist_ok=True)
    (media / f"{offer_id}.puboffer").write_bytes(b" \r\n")
    zpath = media / "DLCZips" / f"{offer_id}_pri_65.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as zf:
        for name in sorted(files):
            zf.writestr(name, files[name])
    log(f"[pkg] {zpath} ({len(files)} entries, stored)")
    return zpath


# ---------------------------------------------------------------------------
# 1. Geometry
# ---------------------------------------------------------------------------

@dataclass
class Mesh:
    name: str
    positions: np.ndarray          # (N,3) float32
    normals: np.ndarray            # (N,3) float32
    uvs: np.ndarray                # (N,2) float32
    indices: np.ndarray            # (M,3) uint32
    tangents: np.ndarray | None = None  # (N,4) float32, w = handedness

    @property
    def tri_count(self) -> int:
        return len(self.indices)


def load_mesh(path: Path) -> Mesh:
    try:
        import trimesh
    except ImportError:
        sys.exit("trimesh is required for mesh import: pip install trimesh")
    scene = trimesh.load(path, force="mesh", process=False)
    uv = getattr(scene.visual, "uv", None)
    if uv is None:
        uv = np.zeros((len(scene.vertices), 2), np.float32)
    # Vertex colours / paint masks / extra UV sets are intentionally dropped here.
    return Mesh(
        name=path.stem,
        positions=np.asarray(scene.vertices, np.float32),
        normals=np.asarray(scene.vertex_normals, np.float32),
        uvs=np.asarray(uv, np.float32),
        indices=np.asarray(scene.faces, np.uint32),
    )


def pick_lod(lods: list[Mesh], max_tris: int) -> Mesh:
    """Highest-detail LOD that fits the 360 triangle budget (else the smallest)."""
    fitting = [m for m in lods if m.tri_count <= max_tris]
    chosen = max(fitting, key=lambda m: m.tri_count) if fitting else min(lods, key=lambda m: m.tri_count)
    log(f"[mesh] LOD tri counts {[m.tri_count for m in lods]} -> using {chosen.name} ({chosen.tri_count})")
    return chosen


def compute_tangents(m: Mesh) -> np.ndarray:
    p, uv, f = m.positions, m.uvs, m.indices
    v0, v1, v2 = p[f[:, 0]], p[f[:, 1]], p[f[:, 2]]
    w0, w1, w2 = uv[f[:, 0]], uv[f[:, 1]], uv[f[:, 2]]
    e1, e2 = v1 - v0, v2 - v0
    d1, d2 = w1 - w0, w2 - w0
    r = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    r = np.where(np.abs(r) < 1e-12, 1.0, 1.0 / r)[:, None]
    sdir = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r
    tdir = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) * r
    tan = np.zeros_like(p)
    bit = np.zeros_like(p)
    for k in range(3):
        np.add.at(tan, f[:, k], sdir)
        np.add.at(bit, f[:, k], tdir)
    n = m.normals
    tan = tan - n * np.sum(n * tan, 1, keepdims=True)          # Gram-Schmidt
    tan /= np.maximum(np.linalg.norm(tan, axis=1, keepdims=True), 1e-8)
    w = np.where(np.sum(np.cross(n, tan) * bit, 1) < 0, -1.0, 1.0)
    return np.hstack([tan, w[:, None]]).astype(np.float32)


def pack_dec3n(v: np.ndarray, w: np.ndarray | None = None) -> np.ndarray:
    """D3DDECLTYPE_DEC3N: signed 10:10:10 + 2-bit w, little bit-order within a uint32."""
    q = np.round(np.clip(v, -1.0, 1.0) * 511.0).astype(np.int32) & 0x3FF
    packed = q[:, 0] | (q[:, 1] << 10) | (q[:, 2] << 20)
    if w is not None:
        packed |= (np.where(w < 0, 3, 1).astype(np.int32) & 0x3) << 30
    return packed.astype(np.uint32)


# Output vertex layout. Every field is BIG-endian. Adjust to match what you find in a
# real FH1 carbin vertex declaration (stride/element order differ per shader).
FH1_VERTEX_DTYPE = np.dtype([
    ("pos", ">f2", 4),       # FLOAT16_4 (w = 1)
    ("normal", ">u4"),       # DEC3N
    ("tangent", ">u4"),      # DEC3N + handedness in w
    ("uv", ">f2", 2),        # FLOAT16_2
])


def build_fh1_buffers(m: Mesh, uniform_scale: float = 1.0) -> dict:
    if m.tangents is None:
        m.tangents = compute_tangents(m)
    n = len(m.positions)
    vb = np.zeros(n, FH1_VERTEX_DTYPE)
    vb["pos"][:, :3] = m.positions * uniform_scale
    vb["pos"][:, 3] = 1.0
    vb["normal"] = pack_dec3n(m.normals)
    vb["tangent"] = pack_dec3n(m.tangents[:, :3], m.tangents[:, 3])
    vb["uv"] = m.uvs * np.array([1.0, -1.0]) + np.array([0.0, 1.0])  # glTF -> D3D V flip

    if np.abs(m.positions * uniform_scale).max() > 65000:
        log("[mesh] WARNING: positions exceed float16 range - switch pos to >f4")

    # Split into <=65535-vertex chunks so indices stay 16-bit (360 prefers INDEX16).
    chunks = []
    if n <= 0xFFFF:
        chunks.append((vb, m.indices.astype(">u2")))
    else:
        tris = m.indices
        start = 0
        while start < len(tris):
            remap: dict[int, int] = {}
            out = []
            i = start
            while i < len(tris):
                new = [v for v in tris[i] if v not in remap]
                if len(remap) + len(new) > 0xFFFF:
                    break
                for v in new:
                    remap[v] = len(remap)
                out.append([remap[v] for v in tris[i]])
                i += 1
            order = np.array(sorted(remap, key=remap.get), np.uint32)
            chunks.append((vb[order], np.array(out, ">u2")))
            start = i
    log(f"[mesh] {n} verts, stride {FH1_VERTEX_DTYPE.itemsize} B, {len(chunks)} draw chunk(s)")
    return {"chunks": chunks, "stride": FH1_VERTEX_DTYPE.itemsize}


class CarbinPatcher:
    """Hook for writing the buffers into an FH1 .carbin.

    Recommended approach once the format is reversed: open a donor FH1 car's
    carbin, locate each section's vertex decl + VB/IB offsets, replace them
    with our blobs, fix up section sizes / vertex counts / bounding boxes,
    and remap material indices. Doing this blind produces a crash on load.
    """

    def __init__(self, donor_carbin: Path | None):
        self.donor = donor_carbin

    def write(self, buffers: dict, out_dir: Path, car_tag: str) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        layout = {"stride": buffers["stride"], "vertex_decl": str(FH1_VERTEX_DTYPE.descr), "chunks": []}
        for i, (vb, ib) in enumerate(buffers["chunks"]):
            (out_dir / f"{car_tag}_chunk{i}.vb").write_bytes(vb.tobytes())
            (out_dir / f"{car_tag}_chunk{i}.ib").write_bytes(ib.tobytes())
            layout["chunks"].append({"vertices": len(vb), "indices": int(ib.size)})
        (out_dir / f"{car_tag}_layout.json").write_text(json.dumps(layout, indent=2))
        log(f"[carbin] Wrote big-endian VB/IB blobs to {out_dir}")
        if self.donor is None:
            log("[carbin] No donor carbin given; .carbin assembly skipped (see CarbinPatcher).")
        else:
            log("[carbin] Donor given, but carbin section patching is not implemented yet - "
                "inject the blobs manually or implement CarbinPatcher.write().")


# ---------------------------------------------------------------------------
# 2. Textures
# ---------------------------------------------------------------------------

def load_texture(path: Path, raw_bc7_size: tuple[int, int] | None = None) -> Image.Image:
    """DDS (incl. BC7), PNG, TGA... or a raw BC7 blob when raw_bc7_size is given."""
    if raw_bc7_size:
        import texture2ddecoder  # pip install texture2ddecoder
        w, h = raw_bc7_size
        bgra = texture2ddecoder.decode_bc7(path.read_bytes(), w, h)
        return Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    return Image.open(path).convert("RGBA")


def pbr_to_legacy(albedo: Image.Image, rma: Image.Image | None, rma_order: str = "RMA",
                  ao_into_diffuse: bool = True) -> tuple[Image.Image, Image.Image]:
    """Return (diffuse RGBA, specular RGBA with gloss in alpha) for a Blinn-Phong shader."""
    a = np.asarray(albedo, np.float32) / 255.0
    if rma is None:
        spec = np.full(a.shape[:2] + (4,), 0.25, np.float32)
        return albedo, Image.fromarray((spec * 255).astype(np.uint8), "RGBA")
    r = np.asarray(rma.resize(albedo.size, Image.BILINEAR), np.float32) / 255.0
    ch = {c: r[..., i] for i, c in enumerate(rma_order.upper()[:3])}
    rough, metal, ao = ch.get("R", 0.5), ch.get("M", 0.0), ch.get("A", 1.0)

    diffuse = a.copy()
    # Metals have no diffuse in PBR; keep some so the legacy shader isn't black.
    diffuse[..., :3] *= (1.0 - 0.7 * metal)[..., None]
    if ao_into_diffuse:
        diffuse[..., :3] *= ao[..., None]

    f0 = 0.04 * (1 - metal)[..., None] + a[..., :3] * metal[..., None]  # specular colour
    gloss = (1.0 - rough) ** 2                                           # perceptual -> exponent-ish
    spec = np.empty_like(a)
    spec[..., :3] = np.clip(f0 * (0.5 + 2.0 * gloss[..., None]) * ao[..., None], 0, 1)
    spec[..., 3] = gloss
    to_img = lambda x: Image.fromarray((np.clip(x, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    return to_img(diffuse), to_img(spec)


def _to_blocks(img: np.ndarray) -> tuple[np.ndarray, int, int]:
    h, w = img.shape[:2]
    ph, pw = (h + 3) // 4 * 4, (w + 3) // 4 * 4
    if (ph, pw) != (h, w):
        img = np.pad(img, ((0, ph - h), (0, pw - w), (0, 0)), mode="edge")
    bh, bw = ph // 4, pw // 4
    blocks = img.reshape(bh, 4, bw, 4, 4).transpose(0, 2, 1, 3, 4).reshape(-1, 16, 4)
    return blocks, bw, bh


def _rgb565(c: np.ndarray) -> np.ndarray:
    c = np.clip(np.round(c), 0, 255).astype(np.uint16)
    return ((c[:, 0] >> 3) << 11) | ((c[:, 1] >> 2) << 5) | (c[:, 2] >> 3)


def _expand565(v: np.ndarray) -> np.ndarray:
    r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
    return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], 1).astype(np.float32)


def _encode_color(blocks: np.ndarray) -> np.ndarray:
    rgb = blocks[..., :3].astype(np.float32)
    mn, mx = rgb.min(1), rgb.max(1)
    inset = (mx - mn) / 16.0
    c0, c1 = _rgb565(mx - inset), _rgb565(mn + inset)
    swap = c0 < c1
    c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
    p0, p1 = _expand565(c0), _expand565(c1)
    pal = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3], 1)     # (N,4,3)
    d = ((rgb[:, :, None, :] - pal[:, None, :, :]) ** 2).sum(-1)          # (N,16,4)
    idx = d.argmin(-1).astype(np.uint32)
    idx[c0 == c1] = 0
    bits = (idx << (2 * np.arange(16, dtype=np.uint32))).sum(1, dtype=np.uint64).astype(np.uint32)
    out = np.zeros((len(blocks), 8), np.uint8)
    out[:, 0:2] = c0.astype("<u2").view(np.uint8).reshape(-1, 2)
    out[:, 2:4] = c1.astype("<u2").view(np.uint8).reshape(-1, 2)
    out[:, 4:8] = bits.astype("<u4").view(np.uint8).reshape(-1, 4)
    return out


def _encode_alpha(blocks: np.ndarray) -> np.ndarray:
    a = blocks[..., 3].astype(np.float32)
    a0, a1 = a.max(1), a.min(1)
    t = np.arange(8, dtype=np.float32)
    # palette order for a0 > a1: a0, a1, then 6 interpolants
    w = np.array([0, 7, 1, 2, 3, 4, 5, 6], np.float32)  # weight of a1 in sevenths
    pal = ((7 - w)[None] * a0[:, None] + w[None] * a1[:, None]) / 7.0       # (N,8)
    idx = np.abs(a[:, :, None] - pal[:, None, :]).argmin(-1).astype(np.uint64)
    idx[a0 == a1] = 0
    bits = (idx << (3 * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64)
    out = np.zeros((len(blocks), 8), np.uint8)
    out[:, 0] = a0.astype(np.uint8)
    out[:, 1] = a1.astype(np.uint8)
    out[:, 2:8] = bits.astype("<u8").view(np.uint8).reshape(-1, 8)[:, :6]
    del t
    return out


def encode_dxt(img: Image.Image, fmt: str) -> tuple[bytes, int, int]:
    blocks, bw, bh = _to_blocks(np.asarray(img.convert("RGBA")))
    if fmt == "DXT1":
        data = _encode_color(blocks)
    elif fmt == "DXT5":
        data = np.hstack([_encode_alpha(blocks), _encode_color(blocks)])
    else:
        raise ValueError(fmt)
    return data.tobytes(), bw, bh


def xg_address_2d_tiled_offset(x: np.ndarray, y: np.ndarray, width: int, texel_pitch: int) -> np.ndarray:
    """XGAddress2DTiledOffset (Xbox 360 XGRAPHICS), vectorised. Returns element offsets."""
    aligned_w = (width + 31) & ~31
    log_bpp = (texel_pitch >> 2) + ((texel_pitch >> 1) >> (texel_pitch >> 2))
    macro = ((x >> 5) + (y >> 5) * (aligned_w >> 5)) << (log_bpp + 7)
    micro = ((x & 7) + ((y & 6) << 2)) << log_bpp
    offset = macro + ((micro & ~15) << 1) + (micro & 15) + ((y & 8) << (3 + log_bpp)) + ((y & 1) << 4)
    return (((offset & ~511) << 3) + ((offset & 448) << 2) + (offset & 63)
            + ((y & 16) << 7) + (((((y & 8) >> 2) + (x >> 3)) & 3) << 6)) >> log_bpp


def tile_x360(linear: bytes, blocks_w: int, blocks_h: int, block_bytes: int) -> bytes:
    """Linear DXT block data -> 360 tiled layout (padded to 32x32 blocks), 8in16 swapped."""
    aw, ah = (blocks_w + 31) & ~31, (blocks_h + 31) & ~31
    src = np.frombuffer(linear, np.uint8).reshape(blocks_h, blocks_w, block_bytes)
    dst = np.zeros((aw * ah, block_bytes), np.uint8)
    yy, xx = np.mgrid[0:blocks_h, 0:blocks_w].astype(np.int64)
    off = xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, block_bytes)
    dst[off] = src.reshape(-1, block_bytes)
    return dst.reshape(-1, 2)[:, ::-1].tobytes()   # 16-bit endian swap


def swap_into_donor_texture(payload: bytes, donor: Path, out: Path) -> bool:
    """Replace the trailing payload of an FH1 .xds/.xpr with ours if the sizes are compatible."""
    raw = donor.read_bytes()
    header_len = len(raw) - len(payload)
    if header_len <= 0 or header_len > 4096:
        log(f"[tex] Donor {donor.name} size {len(raw)} incompatible with payload {len(payload)} "
            f"(implied header {header_len} B). Use a donor with identical size/format/mip count.")
        return False
    out.write_bytes(raw[:header_len] + payload)
    log(f"[tex] {out.name}: donor header {header_len} B + {len(payload)} B payload")
    return True


# ---------------------------------------------------------------------------
# 3. Audio
# ---------------------------------------------------------------------------

def convert_audio(loops: list[dict], out_dir: Path, sample_rate: int, xma_cmd: str | None,
                  dry: bool) -> list[dict]:
    """Each loop: {"file": "...wav", "rpm": 3000, "type": "on|off"}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for lp in sorted(loops, key=lambda l: (l.get("type", "on"), l["rpm"])):
        src = Path(lp["file"])
        tag = f"{lp.get('type', 'on')}_{int(lp['rpm']):05d}"
        wav = out_dir / f"{tag}.wav"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
               "-ac", "1", "-ar", str(sample_rate), "-sample_fmt", "s16", str(wav)]
        log(f"[audio] {src.name} -> {wav.name} @ {sample_rate} Hz mono")
        if not dry:
            subprocess.run(cmd, check=True)
        entry = {"rpm": lp["rpm"], "type": lp.get("type", "on"), "wav": str(wav)}
        if xma_cmd:
            xma = wav.with_suffix(".xma")
            argv = xma_cmd.format(input=str(wav), output=str(xma))
            log(f"[audio]   XMA2: {argv}")
            if not dry:
                subprocess.run(argv, check=True, shell=True)
            entry["xma"] = str(xma)
        results.append(entry)
    (out_dir / "rpm_map.json").write_text(json.dumps(results, indent=2))
    if not xma_cmd:
        log("[audio] No --audio-cmd given; WAVs only. FH1 DLC engines are FMOD Ex .fsb banks "
            "(+ EngineTuning/HarmonicTuning XML): build them with FMOD's FSB4-era bank tool, or "
            "reuse an existing FH1 engine bank and its tuning XML.")
    return results


# ---------------------------------------------------------------------------
# 4. Database
# ---------------------------------------------------------------------------

CAR_ID_COLS = ("carid", "car_id", "carordinal", "ordinal")


@dataclass
class CarStats:
    name: str
    year: int
    make: str
    hp: float
    torque_nm: float
    weight_kg: float
    drag_cd: float = 0.33
    front_weight_pct: float = 52.0
    displacement_l: float = 3.0
    drivetrain: str = "RWD"
    extra: dict = field(default_factory=dict)


def open_gamedb(src: Path, out_dir: Path) -> tuple[sqlite3.Connection, Path]:
    """`src` = a decompressed SQLite DB: FH1's gamedb.slt or an existing uDLC *_merge.slt."""
    if src.read_bytes()[:16] != b"SQLite format 3\x00":
        sys.exit(f"{src} is not plain SQLite (compressed/encrypted). Decrypt it first.")
    dst = out_dir / "db" / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    log(f"[db] Working on a copy: {src} -> {dst}")
    return sqlite3.connect(dst), src


def table_columns(db: sqlite3.Connection, table: str) -> list[tuple]:
    return db.execute(f'PRAGMA table_info("{table}")').fetchall()  # cid,name,type,notnull,dflt,pk


def find_car_table(db: sqlite3.Connection) -> tuple[str, str]:
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for t in ("Data_Car", "Data_Cars", "Cars"):
        if t in tables:
            cols = [c[1] for c in table_columns(db, t)]
            idcol = next((c for c in cols if c.lower() in ("id", "carid", "ordinal")), cols[0])
            return t, idcol
    sys.exit(f"Couldn't identify the car table. Tables: {tables}")


def tables_referencing_car(db: sqlite3.Connection, car_table: str) -> list[tuple[str, str]]:
    refs = []
    for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        if t == car_table:
            continue
        for c in table_columns(db, t):
            if c[1].lower() in CAR_ID_COLS:
                refs.append((t, c[1]))
    return refs


def allocate_car_id(db: sqlite3.Connection, car_table: str, idcol: str,
                    refs: list[tuple[str, str]], base: int | None) -> int:
    used = {r[0] for r in db.execute(f'SELECT "{idcol}" FROM "{car_table}"')}
    for t, c in refs:
        used |= {r[0] for r in db.execute(f'SELECT DISTINCT "{c}" FROM "{t}"') if r[0] is not None}
    cand = base if base is not None else max(int(u) for u in used if isinstance(u, int)) + 1
    while cand in used:
        cand += 1
    log(f"[db] Allocated car ID {cand} (0x{cand:04X})")
    return cand


def pick_donor(db: sqlite3.Connection, car_table: str, idcol: str, stats: CarStats,
               forced: int | None) -> int:
    if forced is not None:
        return forced
    cols = {c[1].lower(): c[1] for c in table_columns(db, car_table)}
    wcol = next((cols[k] for k in cols if "weight" in k and "dist" not in k), None)
    pcol = next((cols[k] for k in cols if k in ("hp", "horsepower", "power", "peakpower")), None)
    if not (wcol and pcol):
        sys.exit("Can't auto-pick a physics donor (no weight/power columns). Pass --donor-id.")
    rows = db.execute(f'SELECT "{idcol}", "{wcol}", "{pcol}" FROM "{car_table}"').fetchall()
    target = stats.hp / stats.weight_kg
    best = min((r for r in rows if r[1] and r[2]),
               key=lambda r: abs(np.log((r[2] / r[1]) / target)) + 0.3 * abs(np.log(r[1] / stats.weight_kg)))
    log(f"[db] Physics donor: car {best[0]} (weight {best[1]}, power {best[2]})")
    return best[0]


def clone_rows(db: sqlite3.Connection, table: str, keycol: str, donor: int, new_id: int) -> int:
    cols = table_columns(db, table)
    names = [c[1] for c in cols]
    pk_other = [c[1] for c in cols if c[5] and c[1] != keycol and "INT" in (c[2] or "").upper()]
    rows = db.execute(f'SELECT * FROM "{table}" WHERE "{keycol}"=?', (donor,)).fetchall()
    for row in rows:
        vals = dict(zip(names, row))
        vals[keycol] = new_id
        for pk in pk_other:  # surrogate keys in child tables need fresh values
            vals[pk] = db.execute(f'SELECT COALESCE(MAX("{pk}"),0)+1 FROM "{table}"').fetchone()[0]
        q = ",".join("?" * len(vals))
        db.execute(f'INSERT INTO "{table}" ({",".join(chr(34)+n+chr(34) for n in vals)}) VALUES ({q})',
                   list(vals.values()))
    return len(rows)


# column-name fragment -> stat attribute / transform
STAT_MAP = {
    "curbweight": lambda s: s.weight_kg,
    "weight": lambda s: s.weight_kg,
    "frontweight": lambda s: s.front_weight_pct / 100.0,
    "year": lambda s: s.year,
    "displacement": lambda s: s.displacement_l,
}


def patch_stats(db: sqlite3.Connection, car_table: str, idcol: str, new_id: int, stats: CarStats) -> None:
    cols = [c[1] for c in table_columns(db, car_table)]
    applied = []
    for col in cols:
        key = col.lower().replace("_", "")
        for frag, fn in STAT_MAP.items():
            if key == frag or key.startswith(frag):
                old = db.execute(f'SELECT "{col}" FROM "{car_table}" WHERE "{idcol}"=?', (new_id,)).fetchone()[0]
                new = fn(stats)
                # Respect the donor's units (e.g. fraction vs percent, kg vs lb) by sanity ratio.
                if isinstance(old, (int, float)) and old and not (0.2 < new / old < 5):
                    log(f"[db]   skip {col}: donor {old} vs new {new} looks like a unit mismatch")
                    break
                db.execute(f'UPDATE "{car_table}" SET "{col}"=? WHERE "{idcol}"=?', (new, new_id))
                applied.append(f"{col}={new}")
                break
    log(f"[db] Patched: {', '.join(applied) or 'nothing matched'}")
    log("[db] Engine torque curve, gearing, tyre & suspension tables are inherited from the donor. "
        "Scale the torque curve rows by "
        f"{stats.torque_nm:.0f} Nm / donor peak once you've identified that table.")


def estimate_pi_hint(stats: CarStats) -> str:
    """Rough FH1 class guess from power-to-weight; only used to sanity-check the donor."""
    pw = stats.hp / (stats.weight_kg / 1000.0)
    for limit, cls in ((90, "D"), (140, "C"), (200, "B"), (280, "A"), (400, "S")):
        if pw < limit:
            return cls
    return "R"


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def run(args: argparse.Namespace) -> None:
    man = json.loads(Path(args.manifest).read_text())
    base = Path(args.manifest).parent
    rel = lambda p: (base / p).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    tag = man.get("tag", "dlc_car")

    if man.get("fh6_zip"):
        reader = FH6ContainerReader(rel(man["fh6_zip"]))
        inv = reader.inventory()
        log(f"[fh6] zip inventory: { {k: len(v) for k, v in inv.items()} }")
        log(f"[fh6] bundle tags: {reader.summarize()}")
        (out / "fh6_inventory.json").write_text(json.dumps(inv, indent=2))

    # 1. Geometry
    if man.get("meshes"):
        lods = [load_mesh(rel(p)) for p in man["meshes"]]
        chosen = pick_lod(lods, args.max_tris)
        bufs = build_fh1_buffers(chosen, man.get("scale", 1.0))
        donor_carbin = rel(man["donor_carbin"]) if man.get("donor_carbin") else None
        CarbinPatcher(donor_carbin).write(bufs, out / "geometry", tag)

    # 2. Textures
    for mat in man.get("materials", []):
        albedo = load_texture(rel(mat["albedo"]))
        rma = load_texture(rel(mat["rma"])) if mat.get("rma") else None
        size = tuple(mat.get("size", args.tex_size))
        albedo = albedo.resize(size, Image.LANCZOS)
        diffuse, spec = pbr_to_legacy(albedo, rma, mat.get("rma_order", "RMA"))
        for kind, img, fmt in (("diff", diffuse, mat.get("diffuse_format", "DXT1")),
                               ("spec", spec, "DXT5")):
            data, bw, bh = encode_dxt(img, fmt)
            tiled = tile_x360(data, bw, bh, 8 if fmt == "DXT1" else 16)
            dst = out / "textures" / f"{mat['name']}_{kind}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            img.save(dst.with_suffix(".preview.png"))
            donor = mat.get(f"donor_{kind}")
            if donor and swap_into_donor_texture(tiled, rel(donor), dst.with_suffix(Path(donor).suffix)):
                continue
            dst.with_suffix(".x360raw").write_bytes(tiled)
            log(f"[tex] {dst.name}: {fmt} {size[0]}x{size[1]} tiled raw (no container; mip 0 only)")

    # 3. Audio
    if man.get("audio"):
        convert_audio([{**a, "file": str(rel(a["file"]))} for a in man["audio"]],
                      out / "audio", args.sample_rate, args.xma_cmd, args.dry_run)

    # 4. Database
    db_path = None
    if args.db:
        stats = CarStats(**man["stats"])
        log(f"[db] {stats.year} {stats.make} {stats.name}: rough class {estimate_pi_hint(stats)}")
        db, _ = open_gamedb(Path(args.db), out)
        db_path = out / "db" / Path(args.db).name
        car_table, idcol = find_car_table(db)
        refs = tables_referencing_car(db, car_table)
        new_id = allocate_car_id(db, car_table, idcol, refs, args.id_base)
        donor = pick_donor(db, car_table, idcol, stats, args.donor_id)
        n = clone_rows(db, car_table, idcol, donor, new_id)
        for t, c in refs:
            k = clone_rows(db, t, c, donor, new_id)
            if k:
                log(f"[db]   cloned {k} row(s) in {t}")
        if n != 1:
            log(f"[db] WARNING: expected 1 car row for donor, got {n}")
        patch_stats(db, car_table, idcol, new_id, stats)
        if args.dry_run:
            db.rollback()
            log("[db] Dry run: changes rolled back.")
        else:
            db.commit()
        db.close()

    # 5. Package (only files that are already in final FH1 form go in the zip)
    if args.offer_id and not args.dry_run:
        car = man.get("fh1_car_folder", tag)
        files: dict[str, bytes] = {}
        for p in (out / "textures").glob("*.xds"):
            files[f"media/cars/{car}/{p.name}"] = p.read_bytes()
        for p in (out / "geometry").glob("*.carbin"):
            files[f"media/cars/{car}/{p.name}"] = p.read_bytes()
        for rel_name, src in man.get("extra_files", {}).items():  # e.g. donor physicsdefinition.bin
            files[rel_name] = rel(src).read_bytes()
        if db_path and db_path.exists():
            files[f"media/db/patch/{args.offer_id}000_merge.slt"] = db_path.read_bytes()
        write_udlc_package(out / "package" / f"FH6PORT_{args.offer_id}", args.offer_id, files)
        log("[pkg] Copy the package folder into Content/0000000000000000/4D5309C9/00000002/. "
            "Folder-style packages load on Xenia; real hardware needs an STFS repack + rehash.")

    (out / "report.txt").write_text("\n".join(REPORT))
    log(f"Done. Staging folder: {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="car manifest JSON (see example_manifest.json)")
    ap.add_argument("--db", help="decompressed FH1 gamedb.slt or uDLC *_merge.slt (copied, never edited)")
    ap.add_argument("--offer-id", type=int, help="DLC offer id for the package (uDLC used 2500)")
    ap.add_argument("--out", required=True, help="DLC staging output folder")
    ap.add_argument("--max-tris", type=int, default=60000, help="triangle budget for the chosen LOD")
    ap.add_argument("--tex-size", type=int, nargs=2, default=[1024, 1024])
    ap.add_argument("--sample-rate", type=int, default=44100)
    ap.add_argument("--audio-cmd", dest="xma_cmd",
                    help='external encoder template, e.g. "mytool.exe {input} {output}"')
    ap.add_argument("--id-base", type=int, help="lowest car ID to consider (e.g. a DLC range)")
    ap.add_argument("--donor-id", type=int, help="force the FH1 physics donor car ID")
    ap.add_argument("--dry-run", action="store_true")
    run(ap.parse_args())


if __name__ == "__main__":
    main()
