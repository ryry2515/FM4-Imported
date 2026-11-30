"""Tiny z-buffer rasterizer for sanity previews: zrender(meshes, view, path)."""
import numpy as np
from PIL import Image

VIEWS = {  # (screen-x axis, screen-y axis, depth axis toward viewer sign)
    "side":  (2, 1, 0, -1),
    "top":   (0, 2, 1, +1),
    "front": (0, 1, 2, +1),
    "persp": None,
}


def zrender(meshes, view, path, W=900, H=500, exclude=()):
    P = []; F = []; o = 0
    for m in meshes:
        if any(e in m.name for e in exclude):
            continue
        P.append(m.positions); F.append(m.indices.astype(np.int64) + o); o += len(m.positions)
    P = np.vstack(P).astype(np.float64); F = np.vstack(F)
    if view == "persp":
        a = np.radians(35); b = np.radians(20)
        R = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
        R2 = np.array([[1, 0, 0], [0, np.cos(b), -np.sin(b)], [0, np.sin(b), np.cos(b)]])
        Q = P @ R.T @ R2.T
        sx, sy, sz = Q[:, 0], Q[:, 1], Q[:, 2]
    else:
        ax, ay, az, sgn = VIEWS[view]
        sx, sy, sz = P[:, ax], P[:, ay], P[:, az] * sgn
    s = min((W - 40) / np.ptp(sx), (H - 40) / np.ptp(sy))
    X = (sx - sx.min()) * s + 20; Y = H - ((sy - sy.min()) * s + 20); Z = sz
    n = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    L = np.array([0.4, 0.8, 0.45]); L /= np.linalg.norm(L)
    shade = 50 + 190 * np.abs(n @ L)
    zb = np.full((H, W), -np.inf); img = np.zeros((H, W), np.float32) + 32
    for i, f in enumerate(F):
        xs, ys, zs = X[f], Y[f], Z[f]
        x0, x1 = int(max(xs.min(), 0)), int(min(xs.max() + 1, W)); y0, y1 = int(max(ys.min(), 0)), int(min(ys.max() + 1, H))
        if x0 >= x1 or y0 >= y1:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
        d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
        if abs(d) < 1e-12:
            continue
        w0 = ((ys[1] - ys[2]) * (gx - xs[2]) + (xs[2] - xs[1]) * (gy - ys[2])) / d
        w1 = ((ys[2] - ys[0]) * (gx - xs[2]) + (xs[0] - xs[2]) * (gy - ys[2])) / d
        w2 = 1 - w0 - w1
        inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        if not inside.any():
            continue
        z = w0 * zs[0] + w1 * zs[1] + w2 * zs[2]
        sub = zb[y0:y1, x0:x1]
        upd = inside & (z > sub)
        sub[upd] = z[upd]
        img[y0:y1, x0:x1][upd] = shade[i]
    Image.fromarray(img.astype(np.uint8)).save(path)
