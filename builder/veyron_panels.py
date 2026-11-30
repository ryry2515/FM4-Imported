"""Make the Bugatti Veyron's side panels follow the second (stripe) colour like FM4.

FM4 paints the Veyron's fenders / side strips with the swatch's second colour (Combo_Colors_Exceptions.ColorStripe).
The converted car has those panels baked red into nodamage*.xds (alpha 255 = never painted), so every swatch leaves
them red. FH1 paints a second zone with its `body_2` material (the Mini roof, Challenger stripes), so:

  1. triangles of the `body` material whose UV lands on a baked-red panel are moved to a new `body_2` sub
     (same split as drl_geometry), in every carbin of the car and every LOD,
  2. those texture areas become paintable (alpha 0, black RGB like the rest of the painted body) in nodamage_LOD0.xds
     and nodamage.xds, every mip level; blocks the panels do not touch stay byte-identical.

python veyron_panels.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER      (originals untouched; only the Veyron's archive is copied)
"""
from __future__ import annotations

import argparse
import os
import copy
import io
import struct
import shutil
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import binary_dilation

import fh1_carbin as fc
import fm4_to_fh1 as cv
import fh6_to_fh1 as f6
import xds_view as xv
from fh1_port_textures import xds_info

CAR = "BUG_Veyron_09"
BADGE_ROWS = 230               # atlas rows (at 2048) holding badges / logos, never body panels
MODE = os.environ.get("VEY_MODE", "both")   # both | texture | model (for bisecting a crash)
DILATE = 3                      # px at 2048: also catches the anti-aliased edge of each panel


# ---------------------------------------------------------------------------------------------- texture ---
def panel_mask(rgba: np.ndarray) -> np.ndarray:
    """Baked-red, never-painted pixels (alpha 255) of the full-size texture."""
    return (rgba[:, :, 3] > 200) & (rgba[:, :, 0] > 90) & (rgba[:, :, 1] < 70) & (rgba[:, :, 2] < 70)


def _level_layout(w: int, h: int, size: int):
    """[(offset, w, h)] of the separately tiled mip levels (32x32-block aligned), then the packed tail."""
    out, off, lw, lh = [], 52, w, h
    while lw >= 32 and lh >= 32:
        bw, bh = (lw + 3) // 4, (lh + 3) // 4
        aw, ah = (bw + 31) & ~31, (bh + 31) & ~31
        out.append((off, lw, lh, aw, ah))
        off += aw * ah * 16
        lw //= 2
        lh //= 2
    assert off + 16384 == size, (off, size)       # the rest is one packed tail
    return out


def _maxpool(m: np.ndarray, f: int) -> np.ndarray:
    if f == 1:
        return m
    h, w = m.shape
    return m.reshape(h // f, f, w // f, f).max(axis=(1, 3))


def _encode_block(px: np.ndarray) -> bytes:
    """px: 4x4x4 uint8 RGBA -> one DXT5 block (standard byte order)."""
    p = px.reshape(16, 4).astype(np.int32)
    a = p[:, 3]
    a0, a1 = int(a.max()), int(a.min())
    if a0 == a1:
        abytes = bytes([a0, a1]) + b"\0" * 6
    else:
        pal = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
        idx = np.argmin(np.abs(a[:, None] - np.array(pal)[None, :]), axis=1)
        bits = 0
        for i, v in enumerate(idx):
            bits |= int(v) << (3 * i)
        abytes = bytes([a0, a1]) + bits.to_bytes(6, "little")
    rgb = p[:, :3]
    lum = rgb @ np.array([299, 587, 114])
    hi, lo = rgb[int(lum.argmax())], rgb[int(lum.argmin())]

    def c565(c):
        return ((int(c[0]) >> 3) << 11) | ((int(c[1]) >> 2) << 5) | (int(c[2]) >> 3)

    c0, c1 = c565(hi), c565(lo)
    if c0 < c1:
        c0, c1, hi, lo = c1, c0, lo, hi
    if c0 == c1:
        return abytes + struct.pack("<HHI", c0, c1, 0)

    def expand(v):
        r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
        return np.array([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)])
    e0, e1 = expand(c0), expand(c1)
    pal = np.stack([e0, e1, (2 * e0 + e1) // 3, (e0 + 2 * e1) // 3])
    idx = np.argmin(((rgb[:, None, :] - pal[None, :, :]) ** 2).sum(2), axis=1)
    bits = 0
    for i, v in enumerate(idx):
        bits |= int(v) << (2 * i)
    return abytes + struct.pack("<HHI", c0, c1, bits)


def repaint_texture(data: bytes, mask_full: np.ndarray) -> tuple[bytes, dict]:
    """Panel areas -> alpha 0 + black, every mip level; untouched blocks stay byte-identical."""
    info = xds_info(data)
    assert info["fmt"] in (20, 53) and info["endian"] == 1, info
    w, h = info["w"], info["h"]
    f = mask_full.shape[0] // w
    mask0 = _maxpool(mask_full, f) if f > 1 else mask_full          # to this texture's resolution
    buf = bytearray(data)
    stats = {"levels": 0, "solid": 0, "mixed": 0}
    for lvl, (off, lw, lh, aw, ah) in enumerate(_level_layout(w, h, len(data))):
        m = _maxpool(mask0, 2 ** lvl)
        if not m.any():
            continue
        bw, bh = lw // 4, lh // 4
        n = aw * ah * 16
        raw = np.frombuffer(bytes(buf[off:off + n]), np.uint8)
        raw = raw.reshape(-1, 2)[:, ::-1].reshape(-1, 16).copy()      # 8in16 swap -> standard DXT order, one row/block
        yy, xx = np.mgrid[0:bh, 0:bw].astype(np.int64)
        addr = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 16).reshape(bh, bw)
        cover = m.reshape(bh, 4, bw, 4).sum(axis=(1, 3))
        solid, mixed = cover == 16, (cover > 0) & (cover < 16)
        raw[addr[solid]] = 0                                           # alpha 0, black: the body's painted-zone look
        if mixed.any():
            img = xv_level(buf, off, lw, lh, aw, ah)
            for by, bx in zip(*np.nonzero(mixed)):
                blk = img[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4].copy()
                bm = m[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4]
                blk[bm] = (0, 0, 0, 0)
                raw[addr[by, bx]] = np.frombuffer(_encode_block(blk), np.uint8)
        out = raw.reshape(-1, 2)[:, ::-1].reshape(-1)
        buf[off:off + n] = out.tobytes()
        stats["levels"] += 1
        stats["solid"] += int(solid.sum())
        stats["mixed"] += int(mixed.sum())
    return bytes(buf), stats


def xv_level(buf, off, lw, lh, aw, ah) -> np.ndarray:
    bw, bh = lw // 4, lh // 4
    n = aw * ah * 16
    raw = np.frombuffer(bytes(buf[off:off + n]), np.uint8).reshape(-1, 2)[:, ::-1].reshape(-1, 16)
    yy, xx = np.mgrid[0:bh, 0:bw].astype(np.int64)
    addr = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 16)
    blocks = raw[addr]
    dds = bytearray(128)
    struct.pack_into("<4sIIIIIII", dds, 0, b"DDS ", 124, 0x1007, lh, lw, 0, 0, 1)
    struct.pack_into("<II4s", dds, 76, 32, 4, b"DXT5")
    struct.pack_into("<I", dds, 108, 0x1000)
    return np.array(Image.open(io.BytesIO(bytes(dds) + blocks.tobytes())).convert("RGBA"))


# ---------------------------------------------------------------------------------------------- model ---
def _triangles(sub):
    if sub.index_type == 6:
        return fc.strip_to_list(sub.indices, 0xFFFF if sub.index_size == 2 else 0x00FFFFFF)
    return np.asarray(sub.indices).reshape(-1, 3)


def _as_strips(tris: np.ndarray) -> np.ndarray:
    out = np.empty((len(tris), 4), np.uint32)
    out[:, :3] = tris
    out[:, 3] = 0x00FFFFFF
    return out.ravel()


def split_model(data: bytes, mask_by_lod0: np.ndarray, mask_by_lodn: np.ndarray) -> tuple[bytes, int]:
    car = fc.parse(data)
    additions, moved = {}, 0
    for si, section in enumerate(car.sections):
        for bi, sub in enumerate(list(section.subs)):
            if sub.name.lower() != "body":
                continue
            pool = section.lod0 if sub.lod == 0 else section.lod
            if not pool.count:
                continue
            vert = pool.vertices()
            ou, su, ov, sv = sub.uvxf[:4]
            raw = np.ascontiguousarray(vert[:, 8:12]).view(">u2").reshape(-1, 2).astype(np.float32) / 65535.0
            uv = np.column_stack([raw[:, 0] * su + ou, raw[:, 1] * sv + ov])
            tt = _triangles(sub)
            tt = tt[np.all(tt < len(uv), axis=1)]
            if not len(tt):
                continue
            mask = mask_by_lod0 if sub.lod == 0 else mask_by_lodn
            h, w = mask.shape
            cen = uv[tt].mean(1)
            px = np.clip((cen[:, 0] % 1.0 * w).astype(int), 0, w - 1)
            py = np.clip((cen[:, 1] % 1.0 * h).astype(int), 0, h - 1)
            sel = mask[py, px]
            if not sel.any():
                continue
            panel = copy.deepcopy(sub)
            panel.name = "body_2"
            # FH1's own models only ever use triangle strips (type 6, 2 or 4 byte indices), never lists: write every
            # triangle as its own 3-index strip closed by the 4-byte restart value, orientation unchanged
            panel.index_type = sub.index_type = 6
            panel.index_size = sub.index_size = 4
            panel.indices = _as_strips(tt[sel])
            sub.indices = _as_strips(tt[~sel])
            additions[(si << 16) | bi] = (si << 16) | len(section.subs)
            section.subs.append(panel)
            moved += int(sel.sum())
    if not moved:
        return data, 0
    _, arrays, _ = cv.draw_lists(car.header)
    car.header = cv.set_draw_lists(car.header, [
        [v for e in array for v in ([e, additions[e]] if e in additions else [e])] for array in arrays])
    out = fc.build(car)
    chk = fc.parse(out)
    _, arrays, _ = cv.draw_lists(chk.header)
    assert all((e >> 16) < len(chk.sections) and (e & 65535) < len(chk.sections[e >> 16].subs) for a in arrays for e in a)
    return out, moved


# ---------------------------------------------------------------------------------------------- driver ---
def colour_files(rows, prefix: str, anchor: str) -> dict[str, tuple[str, bytes]]:
    """ColorShaderSettings<sequence>.xml per swatch: body_2 (the panels) is painted with that swatch's second colour.
    FH1 asks for this file by swatch number; body keeps the database colour, only body_2 is overridden."""
    out = {}
    for seq, stripe in rows:
        r, g, b = (stripe >> 16) & 255, (stripe >> 8) & 255, stripe & 255
        xml = ('<ShaderSettings>\n  <body_2>\n    <PaintColor r="%.6f" g="%.6f" b="%.6f" a="1.000000"/>\n'
               '  </body_2>\n</ShaderSettings>\n' % (r / 255, g / 255, b / 255))
        out[f"{prefix}ColorShaderSettings{seq}.xml"] = (anchor, xml.encode())
    return out


def patch_archive(zf: zipfile.ZipFile, prefix: str, swatches=()) -> tuple[dict[str, bytes], dict, dict]:
    names = {n.lower(): n for n in zf.namelist()}
    tex_big = names[prefix + "nodamage_lod0.xds"]
    tex_small = names[prefix + "nodamage.xds"]
    big = zf.read(tex_big)
    small = zf.read(tex_small)
    rgba_big = np.array(xv.decode(big).convert("RGBA"))
    panel = panel_mask(rgba_big)
    panel[:BADGE_ROWS] = False          # the red Bugatti oval badge in the atlas' top strip must stay as it is
    mask2048 = binary_dilation(panel, iterations=DILATE)
    mask2048[:BADGE_ROWS] = False
    mask1024 = _maxpool(mask2048, 2)
    updates: dict[str, bytes] = {}
    report = {"panel_pixels": int(panel.sum())}
    for key in (prefix + CAR.lower() + ".carbin", prefix + CAR.lower() + "_lod0.carbin", prefix + CAR.lower() + "_cockpit.carbin"):
        if key not in names:
            continue
        if MODE == "texture":
            continue
        data, moved = split_model(zf.read(names[key]), mask2048, mask1024)
        report[key.rsplit("/", 1)[1]] = moved
        if moved:
            updates[names[key]] = data
            stripped = prefix + "stripped_" + key.rsplit("/", 1)[1]
            if stripped in names:
                updates[names[stripped]] = fc.build(fc.parse(data), stripped=True)
    if MODE != "model":
        new_big, st1 = repaint_texture(big, mask2048)
        new_small, st2 = repaint_texture(small, mask2048)
        updates[tex_big], updates[tex_small] = new_big, new_small
        report["texture_2048"], report["texture_1024"] = st1, st2
    extra = colour_files(swatches, prefix.replace(prefix.split('/')[2], CAR), names[prefix + 'shadersettings.xml']) if MODE != 'model' else {}
    report['colour_files'] = len(extra)
    return updates, report, extra


def write_archive(source: Path, target: Path, updates: dict[str, bytes], extra: dict = None):
    """New archive with every member in the ORIGINAL order and at its natural place: unchanged members' compressed
    bytes are copied as they are, changed ones are recompressed in place (an append-to-the-end rewrite crashed the game)."""
    import fh1_pack
    with zipfile.ZipFile(source) as zr, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zw:
        for zi in zr.infolist():
            if zi.filename in updates:
                info = zipfile.ZipInfo(zi.filename, zi.date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr, info.create_system = zi.external_attr, zi.create_system
                zw.writestr(info, updates[zi.filename], compresslevel=6)
            else:
                fh1_pack._copy_raw(zr, zi, zw)
            for name, (anchor, data) in (extra or {}).items():
                if anchor == zi.filename:
                    info = zipfile.ZipInfo(name, zi.date_time)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr, info.create_system = zi.external_attr, zi.create_system
                    zw.writestr(info, data, compresslevel=6)
    with zipfile.ZipFile(target) as archive:
        want = {n for n in (extra or {})}
        assert [i.filename for i in archive.infolist() if i.filename not in want] == [i.filename for i in zipfile.ZipFile(source).infolist()]
        bad = archive.testzip()
        if bad:
            raise ValueError(f"CRC verification failed: {bad}")


def stage(package: Path, destination: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    dz = package / "Media/DLCZips"
    prefix = f"media/cars/{CAR.lower()}/"
    destination.mkdir(parents=True)
    import sqlite3
    db = sqlite3.connect(f"{next(dz.glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    car_id = db.execute("select Id from Data_Car where MediaName=? collate nocase", (CAR,)).fetchone()[0]
    swatches = db.execute("select Sequence, ColorStripe from Combo_Colors_Exceptions where Ordinal=? and HasStripe=1 order by Sequence", (car_id,)).fetchall()
    print("swatches with a second colour:", len(swatches), flush=True)
    for path in sorted(dz.glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            if not any(n.lower() == prefix + CAR.lower() + ".carbin" for n in zf.namelist()):
                continue
            updates, report, extra = patch_archive(zf, prefix, swatches)
        print(path.name, report, flush=True)
        write_archive(path, destination / path.name, updates, extra)
        print("written", destination / path.name, flush=True)
        return
    raise SystemExit("Veyron archive not found")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    a = ap.parse_args()
    stage(a.package, a.destination)
