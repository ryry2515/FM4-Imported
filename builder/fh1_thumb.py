"""
fh1_thumb.py - render an Autoshow thumbnail for a ported car and encode it as FH1 .xds.

FH1 thumbnail (verified on base-game Thumbnail_*.xds): 768x288 k_8_8_8_8 (fmt 6), tiled, endian 8in32,
one mip. Layout: a 608x288 "hero" 3/4 view on the left and a 288x160 view rotated 90 degrees CCW
into the 160x288 strip on the right (the two sizes in ThumbnailCamSettings.xml). Background alpha 0.
Pixel encode = inverse of decode: RGBA -> BGRA -> reverse each 32-bit word -> XGAddress2DTiledOffset.
"""

from __future__ import annotations

import struct

import numpy as np
from PIL import Image

import fh6_to_fh1 as f6

PAINT = np.array([0.72, 0.06, 0.06])
MATERIAL_RGB = {
    "body": PAINT, "body_2": PAINT, "window": (0.10, 0.12, 0.14), "black_glass": (0.05, 0.05, 0.06),
    "glass": (0.75, 0.78, 0.80), "chrome": (0.80, 0.80, 0.82), "black": (0.08, 0.08, 0.08),
    "rubber_trim": (0.05, 0.05, 0.05), "frame": (0.10, 0.10, 0.10), "undercarriage": (0.12, 0.12, 0.12),
    "interior": (0.12, 0.12, 0.12), "hidhead": (0.95, 0.95, 0.95), "drlwhite": (0.95, 0.95, 0.95),
    "taillight2S": (0.70, 0.05, 0.05), "detail_glass_red": (0.60, 0.04, 0.04), "badge": (0.85, 0.85, 0.85),
    "textured_reflector": (0.85, 0.85, 0.85), "tire": (0.04, 0.04, 0.04), "rim": (0.70, 0.70, 0.72),
}


def _tire(center, radius, width, rim_r, n=28):
    """Simple tire (outer tread + sidewall) and a rim disc, axis along X, FH1 space."""
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    c, s = np.cos(a), np.sin(a)
    hw = width / 2
    ring = lambda r, x: np.stack([np.full(n, x), c * r, s * r], 1)
    out_s, out_i, in_s = ring(radius, -hw), ring(radius, hw), ring(rim_r, hw)
    verts = np.vstack([out_s, out_i, in_s, [[hw, 0, 0]], ring(radius, -hw)]) + center
    tris_t, tris_r = [], []
    for i in range(n):
        j = (i + 1) % n
        tris_t += [[i, j, n + j], [i, n + j, n + i], [n + i, n + j, 2 * n + j], [n + i, 2 * n + j, 2 * n + i]]
        tris_r += [[2 * n + i, 2 * n + j, 3 * n]]
    return verts, np.array(tris_t), np.array(tris_r)


def _render(tri_pos, tri_rgb, view, W, H, ss=2):
    """Flat-shaded z-buffer render. tri_pos: (T,3,3) FH1 space. Returns RGBA uint8 (W,H)."""
    yaw, pitch, margin = view
    ay, ap = np.radians(yaw), np.radians(pitch)
    Ry = np.array([[np.cos(ay), 0, np.sin(ay)], [0, 1, 0], [-np.sin(ay), 0, np.cos(ay)]])
    Rx = np.array([[1, 0, 0], [0, np.cos(ap), -np.sin(ap)], [0, np.sin(ap), np.cos(ap)]])
    P = tri_pos.reshape(-1, 3) @ Ry.T @ Rx.T
    Wx, Hx = W * ss, H * ss
    lo, hi = P.min(0), P.max(0)
    s = min((Wx * (1 - 2 * margin)) / (hi[0] - lo[0]), (Hx * (1 - 2 * margin)) / (hi[1] - lo[1]))
    X = (P[:, 0] - (lo[0] + hi[0]) / 2) * s + Wx / 2
    Y = Hx / 2 - (P[:, 1] - (lo[1] + hi[1]) / 2) * s
    Z = P[:, 2]
    X, Y, Z = X.reshape(-1, 3), Y.reshape(-1, 3), Z.reshape(-1, 3)
    n = np.cross(tri_pos[:, 1] - tri_pos[:, 0], tri_pos[:, 2] - tri_pos[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    light = np.array([-0.35, 0.85, -0.4]); light /= np.linalg.norm(light)
    shade = 0.35 + 0.65 * np.abs(n @ light)
    col = np.clip(tri_rgb * shade[:, None], 0, 1)
    zb = np.full((Hx, Wx), -np.inf); img = np.zeros((Hx, Wx, 4))
    for i in range(len(X)):
        xs, ys, zs = X[i], Y[i], Z[i]
        x0, x1 = int(max(xs.min(), 0)), int(min(xs.max() + 1, Wx)); y0, y1 = int(max(ys.min(), 0)), int(min(ys.max() + 1, Hx))
        if x0 >= x1 or y0 >= y1:
            continue
        d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
        if abs(d) < 1e-12:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
        w0 = ((ys[1] - ys[2]) * (gx - xs[2]) + (xs[2] - xs[1]) * (gy - ys[2])) / d
        w1 = ((ys[2] - ys[0]) * (gx - xs[2]) + (xs[0] - xs[2]) * (gy - ys[2])) / d
        w2 = 1 - w0 - w1
        m = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        if not m.any():
            continue
        z = w0 * zs[0] + w1 * zs[1] + w2 * zs[2]
        sub = zb[y0:y1, x0:x1]
        u = m & (z > sub)
        sub[u] = z[u]
        img[y0:y1, x0:x1][u] = (*col[i], 1.0)
    im = Image.fromarray((img * 255).astype(np.uint8), "RGBA")
    return np.asarray(im.resize((W, H), Image.LANCZOS))


def render_thumbnail(pieces, wheels, tire_radius=0.33, tire_width=0.24, rim_radius=0.23, paint=None) -> np.ndarray:
    """pieces: fh1_build.Piece list (FH1 space). wheels: list of 4 wheel-centre xyz (FH1 space)."""
    if paint is not None:
        for k in ("body", "body_2"):
            MATERIAL_RGB[k] = np.asarray(paint)
    tp, tc = [], []
    for p in pieces:
        tp.append(p.pos[p.tris]); tc.append(np.tile(MATERIAL_RGB.get(p.material, (0.3, 0.3, 0.3)), (len(p.tris), 1)))
    for w in wheels:
        v, tt, tr = _tire(np.asarray(w), tire_radius, tire_width, rim_radius)
        tp += [v[tt], v[tr]]
        tc += [np.tile(MATERIAL_RGB["tire"], (len(tt), 1)), np.tile(MATERIAL_RGB["rim"], (len(tr), 1))]
    tri_pos, tri_rgb = np.vstack(tp).astype(np.float64), np.vstack(tc)
    hero = _render(tri_pos, tri_rgb, (-35, 12, 0.06), 608, 288)     # front-left 3/4 (FH1 front = -z)
    small = _render(tri_pos, tri_rgb, (-35, 12, 0.08), 288, 160)
    atlas = np.zeros((288, 768, 4), np.uint8)
    atlas[:, :608] = hero
    atlas[:, 608:] = np.rot90(small, 1)
    return atlas


def encode_xds_like(template: bytes, rgba: np.ndarray) -> bytes:
    """Replace the payload of a k_8_8_8_8 tiled thumbnail .xds with rgba (H,W,4)."""
    f = struct.unpack_from(">6I", template, 28)
    fmt, endian = f[1] & 0x3F, (f[1] >> 6) & 3
    w, h = (f[2] & 0x1FFF) + 1, ((f[2] >> 13) & 0x1FFF) + 1
    tiled, pitch = f[0] >> 31, max(((f[0] >> 22) & 0x1FF) * 32, w)
    if fmt not in (6, 50) or rgba.shape[:2] != (h, w):
        raise ValueError(f"template is fmt {fmt} {w}x{h}, image {rgba.shape}")
    px = np.ascontiguousarray(rgba[..., [2, 1, 0, 3]])                # RGBA -> BGRA
    if endian == 2:
        px = px[..., ::-1]
    elif endian == 1:
        px = px[..., [1, 0, 3, 2]]
    aw, ah = (pitch + 31) & ~31, (h + 31) & ~31
    out = np.zeros((len(template) - 52) // 4 * 4, np.uint8).reshape(-1, 4)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.int64)
    off = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 4) if tiled else (yy * pitch + xx).ravel()
    out[off] = px.reshape(-1, 4)
    return template[:52] + out.tobytes() + template[52 + out.size:]


def decode_xds_like(data: bytes) -> np.ndarray:
    """Inverse of encode_xds_like: a k_8_8_8_8 (tiled) thumbnail .xds -> rgba (H, W, 4)."""
    f = struct.unpack_from(">6I", data, 28)
    fmt, endian = f[1] & 0x3F, (f[1] >> 6) & 3
    w, h = (f[2] & 0x1FFF) + 1, ((f[2] >> 13) & 0x1FFF) + 1
    tiled, pitch = f[0] >> 31, max(((f[0] >> 22) & 0x1FF) * 32, w)
    if fmt not in (6, 50):
        raise ValueError(f"not an 8888 texture (fmt {fmt})")
    raw = np.frombuffer(data, np.uint8, (len(data) - 52) // 4 * 4, 52).reshape(-1, 4)
    aw = (pitch + 31) & ~31
    yy, xx = np.mgrid[0:h, 0:w].astype(np.int64)
    off = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, 4) if tiled else (yy * pitch + xx).ravel()
    px = raw[off].reshape(h, w, 4)
    if endian == 2:
        px = px[..., ::-1]
    elif endian == 1:
        px = px[..., [1, 0, 3, 2]]
    return np.ascontiguousarray(px[..., [2, 1, 0, 3]])                # BGRA -> RGBA


# FH1's own thumbnails (measured on its 153 cars): the car faces LEFT; the hero image's car is ~363 px wide
# centred at x 298 with its shadow ending at y 279; the small side view is ~238 px wide centred at 144, ending at
# y 143. FM4's hero faces RIGHT (509 px wide; mirrored here) and its small view already faces RIGHT like FH1's
# (174 px wide; only rescaled). Direction checked on every thumbnail: native hero 153/153 left, small 153/153 right.
HERO_SCALE, HERO_CX, HERO_BOTTOM = 0.713, 298, 279
SMALL_SCALE, SMALL_CX, SMALL_BOTTOM = 1.37, 144, 143
SMALL_FROM_HERO = 238 / 509        # FM4 hero (~509 px wide) -> FH1's small view (~238 px wide)


def _place(img: np.ndarray, scale: float, cx: int, bottom: int, size: tuple[int, int], mirror: bool) -> np.ndarray:
    """Optionally mirror img, scale it about its content and put the content's centre at cx and its bottom edge at `bottom`
    on a transparent canvas of `size` (h, w)."""
    from PIL import Image
    h, w = size
    ys, xs = np.nonzero(img[..., 3] > 40)
    if not len(xs):
        return img
    if mirror:
        img = img[:, ::-1]                                          # face the other way
        x0, x1 = img.shape[1] - 1 - xs.max(), img.shape[1] - 1 - xs.min()   # content columns after the mirror
    else:
        x0, x1 = xs.min(), xs.max()
    y0, y1 = ys.min(), ys.max()
    crop = Image.fromarray(np.ascontiguousarray(img[y0:y1 + 1, x0:x1 + 1]), "RGBA")
    nw, nh = max(1, round(crop.width * scale)), max(1, round(crop.height * scale))
    crop = crop.resize((nw, nh), Image.LANCZOS)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(crop, (int(round(cx - nw / 2)), int(bottom - nh + 1)), crop)
    return np.asarray(out)


def reframe_thumbnail(atlas: np.ndarray) -> np.ndarray:
    """FM4 thumbnail atlas (288x768: 608-wide hero + a 90-degree-rotated 288x160 side view) -> FH1 orientation
    and framing."""
    hero = _place(atlas[:, :608], HERO_SCALE, HERO_CX, HERO_BOTTOM, (288, 608), mirror=True)
    # The strip view (Car Select, brand pages): FH1's own is a 3/4 FRONT view facing right; FM4's own side view is a flat profile, so the
    # two sat next to each other looked different. FM4's hero is a 3/4 front view that faces right (before the mirror above), so it
    # serves as the strip view at FH1's small-view size.
    small = _place(np.ascontiguousarray(atlas[:, :608]), SMALL_FROM_HERO, SMALL_CX, SMALL_BOTTOM, (160, 288), mirror=False)
    out = np.zeros_like(atlas)
    out[:, :608] = hero
    out[:, 608:] = np.rot90(small, 1)
    return out


def reframe_tga(tga: bytes, force: bool = False) -> bytes:
    """An FM4 thumbnail as a TGA -> the same atlas in FH1's orientation and framing, as RLE TGA like UDLC's.
    Unless force, skips an atlas whose hero already looks FH1-sized (not reliable for short cars: pass force=True
    when the source is known to be unprocessed)."""
    import io
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(tga)).convert("RGBA"))
    ys, xs = np.nonzero(a[:, :608, 3] > 40)
    if not force and len(xs) and xs.max() - xs.min() + 1 <= 430:    # most FM4 heroes are >= 456 px (median 509)
        return tga
    buf = io.BytesIO()
    Image.fromarray(reframe_thumbnail(a), "RGBA").save(buf, "TGA", compression="tga_rle")
    return buf.getvalue()
