"""TEST BUILD for the Autoshow brand-page lag: ship every car thumbnail as a DXT5-compressed .xds (Xbox 360 tiled).

Measured 24 Nov 2026: FH1's own Thumbnail_<id>.xds are UNCOMPRESSED 768x288 BGRA (884,788 bytes). With FM4 Imported the biggest brand
pages hold 37-43 cars (FH1's biggest is 16), i.e. ~38 MB of thumbnails per page. DXT5 is 294,964 bytes per thumbnail (3x smaller, 11 MB
for 38 cars). The .tga stays in the archive (a car already in a save may still name it); Data_Car.Thumbnail is pointed at the .xds.

UNTESTED IN GAME: whether the brand page gets faster (needs a console), and whether buying a car still works (an earlier NATIVE
8888 .xds build hung on purchase for an unknown reason, so test the purchase first).

python thumbs_to_dxt.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --fh1-game <FH1 game folder>
Output: the changed archives plus the changed merge databases (patch + patth); copy them over the package's own (Xenia closed).
"""
from __future__ import annotations

import argparse
import io
import re
import shutil
import sqlite3
import struct
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

import fh6_to_fh1 as f6
import fh1_sources as src
import veyron_panels as vp
from xds_view import decode as decode_xds

THUMB = re.compile(r"^(.*/thumbnails/thumbnail_(\d+))\.tga$", re.I)
W, H = 768, 288


def bleed(rgba: np.ndarray) -> np.ndarray:
    """Give fully transparent pixels the mean colour of the opaque pixels in their 4x4 block, so DXT does not blend black fringes in."""
    out = rgba.copy()
    h, w = rgba.shape[:2]
    blocks = out.reshape(h // 4, 4, w // 4, 4, 4)
    opaque = blocks[..., 3] > 0
    n = opaque.sum(axis=(1, 3))
    s = (blocks[..., :3].astype(np.float64) * opaque[..., None]).sum(axis=(1, 3))
    mean = np.where(n[..., None] > 0, s / np.maximum(n[..., None], 1), 0).astype(np.uint8)
    hole = (~opaque) & (n[:, None, :, None] > 0)
    blocks[..., :3] = np.where(hole[..., None], mean[:, None, :, None, :], blocks[..., :3])
    return out


def header_for(w: int, h: int, gamma: bool = True) -> bytes:
    """52-byte .xds header of a tiled single-level DXT5 (k_DXT4_5 = 0x35, 8in16 swap) texture, like the pack's other DXT5 .xds files."""
    aw = (w + 127) & ~127                                  # block width padded to 32 blocks, in texels
    # low byte 0xFE = RGB sign bits 3 = the GPU gamma-decodes the colours when sampling (alpha stays linear), like the car diffuse maps.
    # FH1's own 8888 thumbnails (0x02) hold LINEAR, dark values (median ~34/255) that the game brightens when it draws them. DXT keeps
    # only 5/6-bit block endpoints, which is far too coarse for dark linear values once they are brightened (display error 7.4, colour
    # cast 5.6, 3.5 levels too dark). So encode() stores sRGB-encoded colours and this flag makes the sampler give the linear values back
    # (display error 3.7, cast 2.3, no bias). Build 1 had this flag on linear data (too dark); build 3 had 0x02 on linear data (limited colours).
    word0 = 0x80000000 | ((aw // 32) << 22) | (0xFE if gamma else 0x02)
    fetch = struct.pack(">6I", word0, 0x75, ((h - 1) << 13) | (w - 1), 0xD10, 0, 0xA00)
    return bytes.fromhex("0000000300000001000000000000000000000000ffff0000ffff0000") + fetch


def _q565(c: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """float RGB (N,3) -> (packed 565, the 8-bit colour the GPU expands it to). Rounds to nearest (f6._rgb565 truncates, which darkens
    red/blue more than green and gave the first build a green cast)."""
    c = np.clip(c, 0, 255)
    r, g, b = (np.round(c[:, 0] * 31 / 255).astype(np.int64), np.round(c[:, 1] * 63 / 255).astype(np.int64),
               np.round(c[:, 2] * 31 / 255).astype(np.int64))
    packed = ((r << 11) | (g << 5) | b).astype(np.uint16)
    return packed, np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], 1).astype(np.float32)


def encode_color(blocks: np.ndarray, rounds: int = 6) -> np.ndarray:
    """DXT colour blocks, (N,16,4) RGBA -> (N,8) bytes. Endpoints from the principal axis of each block, then least-squares refinement
    against the 4-colour palette of the quantised endpoints; the best round per block is kept."""
    rgb = blocks[..., :3].astype(np.float64)
    n = len(rgb)
    mean = rgb.mean(1)
    cen = rgb - mean[:, None, :]
    cov = np.einsum("npi,npj->nij", cen, cen)
    _, vec = np.linalg.eigh(cov)
    axis = vec[..., -1]                                                # (N,3) principal axis
    proj = np.einsum("npi,ni->np", cen, axis)
    e0 = mean + axis * proj.max(1)[:, None]
    e1 = mean + axis * proj.min(1)[:, None]
    wt = np.array([1.0, 0.0, 2 / 3, 1 / 3])                           # weight of endpoint 0 for palette index 0..3
    best_err = np.full(n, np.inf)
    best = (np.zeros(n, np.uint16), np.zeros(n, np.uint16), np.zeros((n, 16), np.int64))
    for _ in range(rounds):
        q0, x0 = _q565(e0)
        q1, x1 = _q565(e1)
        pal = wt[None, :, None] * x0[:, None, :] + (1 - wt)[None, :, None] * x1[:, None, :]      # (N,4,3)
        d = ((rgb[:, :, None, :] - pal[:, None, :, :]) ** 2).sum(-1)                              # (N,16,4)
        idx = d.argmin(-1)
        err = np.take_along_axis(d, idx[..., None], -1)[..., 0].sum(1)
        better = err < best_err
        best_err = np.where(better, err, best_err)
        best = (np.where(better, q0, best[0]), np.where(better, q1, best[1]), np.where(better[:, None], idx, best[2]))
        a = wt[idx]                                                                                # (N,16)
        b = 1 - a
        aa, bb, ab = (a * a).sum(1), (b * b).sum(1), (a * b).sum(1)
        ax, bx = np.einsum("np,npc->nc", a, rgb), np.einsum("np,npc->nc", b, rgb)
        det = aa * bb - ab * ab
        ok = det > 1e-6
        safe = np.where(ok, det, 1.0)[:, None]
        n0 = (bb[:, None] * ax - ab[:, None] * bx) / safe
        n1 = (aa[:, None] * bx - ab[:, None] * ax) / safe
        e0, e1 = np.where(ok[:, None], n0, e0), np.where(ok[:, None], n1, e1)
    c0, c1, idx = best
    flat = c0 == c1
    swap = c0 < c1
    c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
    idx = np.where(swap[:, None], np.array([1, 0, 3, 2])[idx], idx)                               # swapping endpoints swaps 0<->1, 2<->3
    idx[flat] = 0
    bits = (idx.astype(np.uint64) << (2 * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64).astype(np.uint32)
    out = np.zeros((n, 8), np.uint8)
    out[:, 0:2] = c0.astype("<u2").view(np.uint8).reshape(-1, 2)
    out[:, 2:4] = c1.astype("<u2").view(np.uint8).reshape(-1, 2)
    out[:, 4:8] = bits.astype("<u4").view(np.uint8).reshape(-1, 4)
    return out


def srgb_encode(rgb: np.ndarray) -> np.ndarray:
    """linear 0..255 -> sRGB-encoded 0..255 (uint8). Xenia samples gamma-flagged textures as sRGB; the 360's PWL gamma is close to it."""
    x = np.clip(rgb.astype(np.float64) / 255.0, 0, 1)
    return np.round(255 * np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)).astype(np.uint8)


def srgb_decode(rgb: np.ndarray) -> np.ndarray:
    y = np.clip(rgb.astype(np.float64) / 255.0, 0, 1)
    return np.round(255 * np.where(y <= 0.04045, y / 12.92, np.power((y + 0.055) / 1.055, 2.4))).astype(np.uint8)


def decode_linear(xds: bytes) -> np.ndarray:
    """What the GPU hands the shader: the DXT5 payload with the gamma flag applied."""
    px = np.array(decode_xds(xds))
    px[..., :3] = srgb_decode(px[..., :3])
    return px


def encode(rgba: np.ndarray, linear: bool = True) -> bytes:
    """linear=True: the pixels are LINEAR light (the thumbnails): store them sRGB-encoded and set the gamma flag.
    linear=False: the pixels are already gamma-space art whose original texture carries the gamma flag (FH1's UI logos, header word0
    0x...FE): store them as they are with the same flag."""
    rgba = np.array(rgba, dtype=np.uint8)
    if linear:
        rgba[..., :3] = srgb_encode(rgba[..., :3])
    blocks, bw, bh = f6._to_blocks(np.ascontiguousarray(rgba))
    data = np.hstack([f6._encode_alpha(blocks), encode_color(blocks)]).tobytes()
    return header_for(rgba.shape[1], rgba.shape[0]) + f6.tile_x360(data, bw, bh, 16)


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    m = a[..., 3] > 8
    d = (a.astype(np.float64) - b.astype(np.float64))[m] if m.any() else (a - b).astype(np.float64)
    mse = (d ** 2).mean()
    return 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)


def main(package: Path, destination: Path, db_from: Path | None = None):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    dz = package / "Media/DLCZips"
    dbs = sorted(dz.glob("*_pri_99/Media/db/*/*_merge.slt"))
    if db_from:                       # use these databases (DIR/patch/x.slt, DIR/patth/x.slt) instead of the installed ones
        dbs = [db_from / d.parent.name / d.name for d in dbs]
    destination.mkdir(parents=True)
    done, worst = [], 99.0
    for path in sorted(dz.glob("*.zip")):
        extra = {}
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                m = THUMB.match(n)
                if not m:
                    continue
                rgba = np.asarray(Image.open(io.BytesIO(src.zread(zf, n))).convert("RGBA"))
                if rgba.shape[:2] != (H, W):
                    print("skip (size)", n, rgba.shape)
                    continue
                xds = encode(rgba)
                back = decode_linear(xds)
                worst = min(worst, psnr(rgba, back))
                extra[m.group(1) + ".xds"] = (n, xds)
                done.append(int(m.group(2)))
        if extra:
            vp.write_archive(path, destination / path.name, {}, extra)
            print("written", path.name, len(extra), "thumbnails", flush=True)
    for dbfile in dbs:
        out_db = destination / dbfile.parent.name / dbfile.name
        out_db.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dbfile, out_db)
        con = sqlite3.connect(out_db)
        n = 0
        for tid in done:
            n += con.execute("update Data_Car set Thumbnail=replace(Thumbnail, ?, ?) where Thumbnail like ?",
                             (f"Thumbnail_{tid}.tga", f"Thumbnail_{tid}.xds", f"%Thumbnail_{tid}.tga")).rowcount
        con.commit()
        print(dbfile.parent.name, dbfile.name, "rows pointed at .xds:", n, con.execute("pragma integrity_check").fetchone(), flush=True)
        con.close()
    print(f"{len(done)} thumbnails, worst PSNR over visible pixels {worst:.1f} dB")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--fh1-game", type=Path, help="unused (kept so the command line matches thumbs_to_xds.py)")
    ap.add_argument("--db-from", type=Path)
    a = ap.parse_args()
    main(a.package, a.destination, a.db_from)
